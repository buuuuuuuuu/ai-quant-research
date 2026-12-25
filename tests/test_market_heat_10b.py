"""Comprehensive MARKET-HEAT-10B verification tests (P0-1..P0-5, P1-1..P1-2)."""

from __future__ import annotations

import json
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_web_workbench import _settings

from ai_quant_assistant.api.app import create_app
from ai_quant_assistant.providers.industry_classification import (
    extract_industries_from_heat_snapshot,
)
from ai_quant_assistant.storage.daily_schedule import DailySyncScheduleService
from ai_quant_assistant.storage.database import DataLayout, LocalDatabase
from ai_quant_assistant.storage.heat_archive import HeatArchiveStore
from ai_quant_assistant.storage.heat_backfill import (
    HeatBackfillStore,
    classify_backfill_skip,
)
from ai_quant_assistant.storage.industry_refresh import IndustrySnapshotService
from ai_quant_assistant.storage.market_heat import HeatStore
from ai_quant_assistant.storage.monitoring import (
    OperationAlertRepository,
    OperationAuditRepository,
    PlatformMonitor,
)
from ai_quant_assistant.storage.operations import (
    DatabaseBackupService,
    ExclusiveOperationLock,
    check_backfill_disk_budget,
)
from ai_quant_assistant.storage.task_repository import OperationTaskRepository


def _seed_security_and_bars(db: LocalDatabase, symbols: list[str], trade_dates: list[date]) -> None:
    with db.connect() as conn:
        for idx, sym in enumerate(symbols):
            sid = f"SEC.{sym}"
            conn.execute(
                """
                INSERT INTO security_master (
                    security_id, symbol, name, exchange, status, source, source_batch_id, updated_at
                ) VALUES (?, ?, ?, 'SSE', 'active', 'test', 'batch-10b', CURRENT_TIMESTAMP)
                ON CONFLICT (security_id) DO NOTHING
                """,
                [sid, sym, f"股票{idx}"],
            )
        conn.execute(
            """
            INSERT INTO sync_batch (batch_id, dataset, status, started_at, ended_at)
            VALUES ('batch-10b', 'daily_bar', 'published', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            ON CONFLICT (batch_id) DO NOTHING
            """
        )
        for d in trade_dates:
            conn.execute(
                """
                INSERT INTO trading_calendar (exchange, trade_date, is_open, source, source_batch_id)
                VALUES ('SSE', ?, TRUE, 'test', 'batch-10b')
                ON CONFLICT (exchange, trade_date) DO NOTHING
                """,
                [d],
            )
        rows = []
        for sym in symbols:
            sid = f"SEC.{sym}"
            for i, d in enumerate(trade_dates):
                c = 10.0 + i * 0.1
                rows.append((sid, d, "qfq", c, c, c, c, 1000.0, 10000.0, "batch-10b", "published"))
        conn.executemany(
            """
            INSERT INTO daily_bar (
                security_id, trade_date, adjustment, open, high, low, close, volume, amount,
                source_batch_id, quality_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )


def test_p0_1_capacity_gfs_prune_and_disk_budget(tmp_path: Path) -> None:
    settings = _settings(tmp_path / "cap")
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    tasks = OperationTaskRepository(db)
    audit = OperationAuditRepository(db)
    op_lock = ExclusiveOperationLock(settings.data_dir / ".operations.lock")
    bdir = settings.backup_dir or (settings.data_dir / "backups")
    backups = DatabaseBackupService(
        database=db,
        backup_dir=bdir,
        tasks=tasks,
        operation_lock=op_lock,
        audit=audit,
    )

    # Seed 10 synthetic backups across 10 consecutive days so GFS keeps 7 daily + weekly anchors.
    bdir.mkdir(parents=True, exist_ok=True)
    now = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
    created_ids = []
    with db.connect() as conn:
        for i in range(10):
            bid = f"bkp-202612{23 - i:02d}"
            created_ids.append(bid)
            bpath = bdir / f"{bid}.duckdb"
            bpath.write_bytes(b"x" * 2048)
            ts = now - timedelta(days=i * 3)
            conn.execute(
                """
                INSERT INTO database_backup (backup_id, database_path, backup_path, size_bytes, sha256, created_at)
                VALUES (?, ?, ?, ?, 'abc', ?)
                """,
                [bid, str(db.path), str(bpath), 2048, ts],
            )
    # Mark oldest backup as the latest verified backup — MUST be protected from prune!
    verified_id = created_ids[-1]
    audit.record(
        "backup_verified",
        actor="admin",
        outcome="success",
        object_type="database_backup",
        object_id=verified_id,
    )

    cap = backups.capacity_summary(cache_dir=settings.cache_dir)
    assert cap["backup_count"] == 10
    assert cap["latest_verified_backup_id"] == verified_id
    assert cap["database_bytes"] > 0

    preview = backups.prune(dry_run=True, keep_daily=3, keep_weekly=1, now=now)
    assert preview["policy"] == "gfs"
    assert preview["protected_verified_backup_id"] == verified_id
    assert verified_id in preview["protected_backup_ids"]
    assert all(c["backup_id"] != verified_id for c in preview["candidates"])
    assert preview["reclaimable_bytes"] == preview["candidate_count"] * 2048

    # Disk budget blocks backfill when free space is below required floor.
    low = check_backfill_disk_budget(
        settings.data_dir,
        estimated_disk_mb=300,
        database_bytes=500 * 1024 * 1024,
        min_free_mb=1024,
        free_bytes_override=100 * 1024 * 1024,
    )
    assert low["ok"] is False
    assert "磁盘可用空间不足" in low["reason"]

    ok = check_backfill_disk_budget(
        settings.data_dir,
        estimated_disk_mb=50,
        database_bytes=10 * 1024 * 1024,
        min_free_mb=128,
        free_bytes_override=10 * 1024 * 1024 * 1024,
    )
    assert ok["ok"] is True

    # Verify API double-confirm guard for GFS prune.
    app = create_app(settings)
    with TestClient(app) as client:
        r_cap = client.get("/api/v1/ops/capacity")
        assert r_cap.status_code == 200
        assert r_cap.json()["backup_count"] == 10

        r_no_confirm = client.post(
            "/api/v1/ops/backups/prune",
            json={"apply": True, "confirm": False, "keep_daily": 7, "keep_weekly": 4},
        )
        assert r_no_confirm.status_code == 422

        r_preview = client.post(
            "/api/v1/ops/backups/prune",
            json={"apply": False, "keep_daily": 3, "keep_weekly": 1},
        )
        assert r_preview.status_code == 200
        assert r_preview.json()["protected_verified_backup_id"] == verified_id


def test_p0_2_backfill_recovery_skip_backoff_lock_and_guards(tmp_path: Path) -> None:
    bf = HeatBackfillStore(tmp_path / "bf")
    symbols = [f"{600000 + i:06d}" for i in range(12)]
    bf.confirm_plan(
        symbols=symbols,
        start_date="2026-01-01",
        end_date="2026-12-23",
        batch_size=10,
        target_days=252,
    )

    # Simulate stale running state left after process crash/restart.
    raw = json.loads(bf.state_path.read_text(encoding="utf-8"))
    raw["status"] = "running"
    raw["current_batch"] = 1
    bf.state_path.write_text(json.dumps(raw), encoding="utf-8")
    recovered = bf.read()
    assert recovered["status"] == "paused"
    assert recovered["current_batch"] is None

    # Skip classification helper.
    assert classify_backfill_skip("listing_days too short", listing_days=40, target_days=252) == "new_ipo_insufficient"
    assert classify_backfill_skip("停牌") == "suspended"
    assert classify_backfill_skip("no_data") == "no_data"
    assert classify_backfill_skip("HTTP 429 rate limit") == "api_failure"

    # Backoff retry succeeds on 2nd attempt + records skipped symbols without queueing retries.
    attempts = {"n": 0}

    def flaky_exec(chunk, sd, ed):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise TimeoutError("transient upstream timeout")
        return {
            "rows_written": 200,
            "skipped": {
                chunk[0]: {"reason": "新股上市时间不足", "listing_days": 30},
                chunk[1]: "停牌",
            },
            "failed": {chunk[2]: "HTTP 503 upstream error"},
        }

    st = bf.run_next_batch(
        executor=flaky_exec,
        max_batches=1,
        max_retries=2,
        backoff_base_seconds=0.01,
    )
    assert attempts["n"] == 2
    assert st["skipped_count"] == 2
    assert st["skipped_reason_counts"]["new_ipo_insufficient"] == 1
    assert st["skipped_reason_counts"]["suspended"] == 1
    assert st["failed_count"] == 1
    assert st["failed_details"][0]["symbol"] == symbols[2]
    assert st["failed_details"][0]["retryable"] is True
    assert st["completed_count"] == 7

    # Operation lock contention guard prevents running backfill alongside daily sync/backup.
    op_lock = ExclusiveOperationLock(tmp_path / ".ops.lock")
    with op_lock.hold():
        with pytest.raises(RuntimeError):
            bf.run_next_batch(
                executor=lambda c, s, e: {"rows_written": 0},
                operation_lock=op_lock,
            )

    # API strictly rejects unconfirmed execute=True (HTTP 409) and disk-low (HTTP 507).
    settings = _settings(tmp_path / "bfapi")
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    _seed_security_and_bars(db, [f"{600000 + i:06d}" for i in range(10)], [date(2026, 12, 22), date(2026, 12, 23)])
    app = create_app(settings)
    with TestClient(app) as client:
        r_unconf = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "execute": True, "allow_network": True},
        )
        assert r_unconf.status_code == 409
        assert "尚未确认" in r_unconf.json()["detail"]

        # Confirm plan first, then verify HTTP 507 when disk space override is tiny.
        r_conf = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "batch_size": 10},
        )
        assert r_conf.status_code == 200
        app.state.disk_free_bytes_override = 1024 * 1024
        r_low = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "execute": True, "allow_network": True},
        )
        assert r_low.status_code == 507

        # Background start & pause endpoints.
        app.state.disk_free_bytes_override = 10 * 1024 * 1024 * 1024
        app.state.breadth_backfill_executor = lambda c, s, e: (time.sleep(0.05) or {"rows_written": 10})
        r_bg = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "action": "start_background", "allow_network": True, "batch_size": 10},
        )
        assert r_bg.status_code == 200
        assert r_bg.json()["status"] == "running"
        r_pause = client.post("/api/v1/market-heat/breadth/backfill/pause", json={"confirm": True})
        assert r_pause.status_code == 200
        r_stat = client.get("/api/v1/market-heat/breadth/backfill/status")
        assert r_stat.status_code == 200


def test_p0_4_industry_observed_snapshot_no_backdate(tmp_path: Path) -> None:
    settings = _settings(tmp_path / "ind")
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    _seed_security_and_bars(db, ["600000", "000001"], [date(2026, 12, 23)])

    svc = IndustrySnapshotService(db, cache_dir=settings.cache_dir)
    assert svc.status()["history_rows"] == 0
    assert svc.status()["history_sufficient"] is False

    # Backdating fetched_at < as_of MUST be rejected.
    with pytest.raises(ValueError, match="禁止回填"):
        svc.save_observed_snapshot(
            {"600000": {"industry_name": "银行", "industry_code": "BK0475"}},
            as_of=date(2026, 12, 23),
            fetched_at=datetime(2026, 12, 22, 16, 0),
        )

    res = svc.save_observed_snapshot(
        {
            "600000": {"industry_name": "银行", "industry_code": "BK0475"},
            "000001": {"industry_name": "银行", "industry_code": "BK0475"},
        },
        as_of=date(2026, 12, 23),
        fetched_at=datetime(2026, 12, 23, 16, 0),
    )
    assert res["status"] == "succeeded"
    assert res["history_mode"] == "observed_snapshot"
    assert res["matched_securities"] == 2
    st = svc.status()
    assert st["current_industry_count"] == 2
    assert st["history_rows"] == 2

    # Helper reads industry tags from local market-heat-v1 parquet file.
    import pyarrow as pa
    import pyarrow.parquet as pq

    hp = tmp_path / "heat_sample.parquet"
    pq.write_table(
        pa.table(
            {
                "key": ["600000", "000001"],
                "kind": ["stock", "stock"],
                "payload": [json.dumps({"industry": "银行"}), json.dumps({"industry": "半导体"})],
            }
        ),
        hp,
    )
    extracted, src_note = extract_industries_from_heat_snapshot(hp)
    assert extracted["600000"]["industry_name"] == "银行"
    assert extracted["000001"]["industry_name"] == "半导体"
    assert src_note is not None

    app = create_app(settings)
    with TestClient(app) as client:
        assert client.get("/api/v1/ops/industry/status").status_code == 200
        assert client.post("/api/v1/ops/industry/refresh", json={"confirm": False}).status_code == 422


def test_p0_5_archive_six_domain_audit(tmp_path: Path) -> None:
    heat = HeatStore(tmp_path / "market-heat-v1")
    arch = HeatArchiveStore(tmp_path / "market-archive-v1")
    # Write a minimal legacy-v1 parquet snapshot without close archive.
    import pyarrow as pa
    import pyarrow.parquet as pq

    p = heat.path("2026-12-22")
    p.parent.mkdir(parents=True, exist_ok=True)
    tbl = pa.table({"kind": ["stock"], "key": ["600000"], "name": ["浦发银行"], "change": [1.2], "amount": [1000.0]})
    pq.write_table(tbl, p)
    audit = arch.audit_archive_completeness(days=["2026-12-21", "2026-12-22"], heat_store=heat)
    assert audit["checked_days"] == 2
    assert audit["summary"]["missing"] == 1
    assert audit["summary"]["partial_unrecoverable"] == 1
    assert len(audit["required_domains"]) == 6
    by_day = {d["date"]: d for d in audit["days"]}
    assert by_day["2026-12-22"]["version"] == "legacy-v1"
    assert "close_price" in by_day["2026-12-22"]["unrecoverable_fields"]
    assert "yesterday_zt" in by_day["2026-12-22"]["unrecoverable_fields"]


def test_p1_1_schedule_disjoint_partial_failed_dedup_and_benchmark(tmp_path: Path) -> None:
    settings = _settings(tmp_path / "sched")
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    tasks = OperationTaskRepository(db)
    audit = OperationAuditRepository(db)

    # Seed benchmark CSI 300 lagging 1 trading day.
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO benchmark_master (benchmark_id, symbol, name, source, source_batch_id)
            VALUES ('INDEX.csi000300', 'csi000300', '沪深300', 'test', 'b0')
            """
        )
        conn.execute(
            """
            INSERT INTO trading_calendar (
                exchange, trade_date, is_open, previous_open_date, next_open_date, session_no, source, source_batch_id
            ) VALUES
                ('SSE', '2026-12-22', TRUE, NULL, '2026-12-23', 1, 'test', 'b0'),
                ('SSE', '2026-12-23', TRUE, '2026-12-22', NULL, 2, 'test', 'b0')
            """
        )
        conn.execute(
            """
            INSERT INTO benchmark_daily_bar (
                benchmark_id, trade_date, close, source, source_batch_id, quality_status
            ) VALUES ('INDEX.csi000300', '2026-12-22', 4005, 'test', 'b0', 'published')
            """
        )

    class StubHeat:
        last_archive_result = {"status": "partial", "missing_fields": ["封单金额"]}

        def refresh(self, report):
            return "2026-12-23"

    class StubSync:
        calls = 0

        def run(self, *, as_of, force=False):
            self.calls += 1
            return {"status": "succeeded", "task_id": "sync-1"}

    sync_stub = StubSync()
    svc = DailySyncScheduleService(
        database=db,
        tasks=tasks,
        audit=audit,
        heat_store=StubHeat(),
        sync_service=sync_stub,
    )
    svc.update(
        enabled=True,
        run_time="16:00",
        cadence="weekdays",
        targets=["incremental_sync", "market_heat"],
        confirm=True,
    )

    bm = svc.check_benchmark_timeliness(date(2026, 12, 23))
    assert bm["timely"] is False
    assert bm["lag_trading_days"] == 1

    t1, _ = svc.request_manual_run(
        confirm=True,
        actor="admin",
        now=datetime(2026, 12, 23, 8, 5, tzinfo=UTC),
        targets=["incremental_sync", "market_heat"],
    )
    done1 = svc.run(t1["task_id"])
    res1 = done1["result"]
    assert res1["status"] == "partial"
    assert res1["partial_targets"] == ["market_heat"]
    assert res1["failed_targets"] == []
    assert set(res1["partial_targets"]).isdisjoint(set(res1["failed_targets"]))
    assert res1["succeeded_targets"] == ["incremental_sync"]
    assert res1["benchmark_timeliness"]["lag_trading_days"] == 1
    assert "duration_ms" in res1["stages"]["market_heat"]

    # Scheduled dedup skips incremental_sync already succeeded today!
    assert svc.has_succeeded_dataset_today("incremental_sync", date(2026, 12, 23)) is True
    assert svc.has_succeeded_dataset_today("market_heat", date(2026, 12, 23)) is False


def test_p1_2_monitor_quality_dedup_recovered_and_financial_conflict(tmp_path: Path) -> None:
    settings = _settings(tmp_path / "mon")
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    alerts = OperationAlertRepository(db)
    audit = OperationAuditRepository(db)
    mon = PlatformMonitor(db, settings, alerts, audit)

    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO security_master (
                security_id, symbol, name, exchange, status, source, source_batch_id, updated_at
            ) VALUES ('SEC.600000', '600000', '浦发', 'SSE', 'active', 'test', 'b-new', CURRENT_TIMESTAMP)
            """
        )
        conn.execute(
            """
            INSERT INTO sync_batch (batch_id, dataset, status, started_at, ended_at)
            VALUES ('b-old1', 'daily_bar', 'failed', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP),
                   ('b-old2', 'daily_bar', 'failed', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP),
                   ('b-new', 'daily_bar', 'published', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP),
                   ('f-1', 'financial_metric', 'failed', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            """
        )
        # Partition failed twice then recovered -> cumulative=2, distinct=1, active=0, recovered=1!
        conn.execute(
            """
            INSERT INTO sync_partition (
                batch_id, partition_key, security_id, adjustment, start_date, end_date, status, error, updated_at
            ) VALUES
                ('b-old1', '600000:qfq:2026', 'SEC.600000', 'qfq', '2026-01-01', '2026-06-01', 'failed', 'timeout 1', '2026-12-20 10:00:00'),
                ('b-old2', '600000:qfq:2026', 'SEC.600000', 'qfq', '2026-01-01', '2026-06-01', 'failed', 'timeout 2', '2026-12-21 10:00:00'),
                ('b-new', '600000:qfq:2026', 'SEC.600000', 'qfq', '2026-01-01', '2026-06-01', 'published', NULL, '2026-12-22 10:00:00')
            """
        )
        # Financial version conflict stays isolated & active.
        conn.execute(
            """
            INSERT INTO financial_sync_partition (
                batch_id, partition_key, security_id, start_date, end_date, status, error, updated_at
            ) VALUES (
                'f-1', '600000:fin:2025', 'SEC.600000', '2025-01-01', '2026-01-01', 'failed',
                'financial version conflict: immutable report revision', '2026-12-23 10:00:00'
            )
            """
        )

    q_all = mon.quality()
    assert q_all["cumulative_failed_count"] == 3
    assert q_all["distinct_failed_count"] == 2
    assert q_all["active_failed_count"] == 1
    assert q_all["recovered_failed_count"] == 1
    assert q_all["financial_version_conflict_count"] == 1
    assert q_all["financial_version_conflicts"][0]["partition_key"] == "600000:fin:2025"

    q_fin = mon.quality(dataset="financial_metric")
    assert q_fin["cumulative_failed_count"] == 1
    assert q_fin["active_failed_count"] == 1
    assert q_fin["recovered_failed_count"] == 0


def test_round1_p0_1_bounded_symbol_retries_exhaustion_and_real_executor_classification(
    tmp_path: Path,
) -> None:
    bf = HeatBackfillStore(tmp_path / "bf_r1")
    syms = [f"{600000 + i:06d}" for i in range(4)]
    bf.confirm_plan(
        symbols=syms,
        start_date="2026-01-01",
        end_date="2026-12-23",
        batch_size=10,
        target_days=252,
        max_symbol_retries=2,
    )

    # First run: sym[0] succeeds, sym[1] non-retryable suspended, sym[2] permanent API error.
    calls: list[list[str]] = []

    def exec_fn(chunk, sd, ed):
        calls.append(list(chunk))
        out_failed = {}
        out_skipped = {}
        if syms[1] in chunk:
            out_skipped[syms[1]] = "停牌"
        if syms[2] in chunk:
            out_failed[syms[2]] = "HTTP 503 upstream error"
        if syms[3] in chunk:
            out_failed[syms[3]] = "新股上市时间不足"
        return {"rows_written": 100, "failed": out_failed, "skipped": out_skipped}

    st1 = bf.run_next_batch(executor=exec_fn, max_batches=1)
    assert st1["completed_count"] == 1
    assert st1["skipped_count"] == 2  # sym[1] suspended + sym[3] non-retryable from failed
    assert st1["failed_count"] == 1
    assert st1["failed_symbols"] == [syms[2]]
    assert st1["symbol_retry_counts"][syms[2]] == 1
    assert st1["exhausted_count"] == 0

    # Simulate restart by creating a brand-new HeatBackfillStore pointing to same root.
    bf_restarted = HeatBackfillStore(tmp_path / "bf_r1")
    assert bf_restarted.read()["symbol_retry_counts"][syms[2]] == 1

    # Second run hits max_symbol_retries=2 -> moves sym[2] to exhausted_symbols, stops auto-retry!
    st2 = bf_restarted.run_next_batch(executor=exec_fn, max_batches=1, retry_only=True)
    assert st2["failed_count"] == 0
    assert st2["exhausted_count"] == 1
    assert st2["exhausted_symbols"] == [syms[2]]
    assert st2["status"] == "partial"  # NEVER complete while exhausted remains!
    assert any(d["symbol"] == syms[2] and d["exhausted"] and not d["retryable"] for d in st2["failed_details"])

    # Background loop must exit cleanly immediately (0 extra calls) because nothing retryable left!
    prev_calls = len(calls)
    bf_restarted.start_background(executor=exec_fn, retry_only=True, pause_seconds=0.01)
    bf_restarted._bg_thread.join(timeout=3)
    assert len(calls) == prev_calls

    # Verify real build_market_sync_executor classification path.
    from ai_quant_assistant.storage.heat_backfill import build_market_sync_executor

    settings = _settings(tmp_path / "real_cls")
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO security_master (security_id, symbol, name, exchange, status, list_date, source, source_batch_id)
            VALUES
                ('SSE.600001', '600001', '正常', 'SSE', 'active', '2020-01-01', 'test', 'b0'),
                ('SSE.600002', '600002', '停牌', 'SSE', 'suspended', '2020-01-01', 'test', 'b0'),
                ('SSE.600003', '600003', '次新', 'SSE', 'active', '2026-12-01', 'test', 'b0')
            """
        )

    import pandas as pd
    from test_heat_breadth import _fake_calendar

    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO security_master (security_id, symbol, name, exchange, status, list_date, source, source_batch_id)
            VALUES
                ('SSE.600004', '600004', '空数据', 'SSE', 'active', '2020-01-01', 'test', 'b0')
            """
        )

    class _FakeSyncProvider:
        name = "fake_akshare"

        def get_trading_calendar(self):
            return _fake_calendar(date(2026, 1, 2), date(2026, 12, 23))

        def get_daily_bars(self, symbol, start_date, end_date, adjustment="qfq"):
            if symbol == "600001":
                raise RuntimeError("HTTP 503 timeout")
            return pd.DataFrame(
                columns=["trade_date", "open", "high", "low", "close", "volume", "amount"]
            )

    real_exec = build_market_sync_executor(
        db, settings=settings, provider_factory=_FakeSyncProvider, mode="incremental"
    )
    out = real_exec(["600001", "600002", "600003", "600004"], "2026-01-01", "2026-12-23")
    assert "600001" in out["failed"]
    assert out["skipped"]["600002"]["classification"] == "suspended"
    assert out["skipped"]["600003"]["classification"] == "new_ipo_insufficient"
    assert out["skipped"]["600004"]["classification"] == "no_data"


def test_round1_p0_2_prune_fail_closed_unverified_and_token_conflict(tmp_path: Path) -> None:
    from ai_quant_assistant.storage.operations import BackupPruneConflictError

    settings = _settings(tmp_path / "prune_r1")
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    tasks = OperationTaskRepository(db)
    audit = OperationAuditRepository(db)
    op_lock = ExclusiveOperationLock(settings.data_dir / ".operations.lock")
    bdir = settings.backup_dir or (settings.data_dir / "backups")
    bdir.mkdir(parents=True, exist_ok=True)
    backups = DatabaseBackupService(
        database=db, backup_dir=bdir, tasks=tasks, operation_lock=op_lock, audit=audit, minimum_count=1, retention_days=1
    )

    now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
    with db.connect() as conn:
        for i in range(4):
            bid = f"bkp-{i}"
            bp = bdir / f"{bid}.duckdb"
            bp.write_bytes(b"z" * 1024)
            conn.execute(
                """INSERT INTO database_backup (backup_id, database_path, backup_path, size_bytes, sha256, created_at)
                   VALUES (?, ?, ?, 1024, 'sha', ?)""",
                [bid, str(db.path), str(bp), now - timedelta(days=10 * i)],
            )

    # No backup_verified audit row -> latest_verified_backup_id MUST be None (never fake verified!).
    assert backups.latest_verified_backup_id() is None
    preview = backups.prune(dry_run=True, now=now)
    assert preview["protected_verified_backup_id"] is None
    assert preview["latest_backup_id"] == "bkp-0"
    assert preview["preview_token"]

    # Legacy age policy apply without confirm/preview_token MUST fail!
    with pytest.raises(ValueError, match="preview_token"):
        backups.prune(dry_run=False, now=now)

    # Changing candidate/protected state after preview MUST raise BackupPruneConflictError!
    audit.record("backup_verified", actor="admin", outcome="success", object_type="database_backup", object_id="bkp-3")
    with pytest.raises(BackupPruneConflictError, match="重新预览"):
        backups.prune(
            dry_run=False,
            confirm=True,
            preview_token=preview["preview_token"],
            now=now,
        )

    # Audit query failure on dry_run=False MUST fail closed!
    with db.connect() as conn:
        conn.execute("DROP TABLE operation_audit")
    with pytest.raises(RuntimeError, match="禁止执行清理"):
        backups.prune(
            dry_run=False,
            confirm=True,
            preview_token=preview["preview_token"],
            now=now,
        )


def test_round1_p0_3_real_heat_store_industry_members_and_no_stale_date(tmp_path: Path) -> None:
    from ai_quant_assistant.providers.industry_classification import (
        read_industry_snapshot_from_heat_parquet,
    )

    cache = tmp_path / "cache"
    heat = HeatStore(cache)
    # Build a REAL snapshot via HeatStore.save() -> writes market-heat-v1 AND market-boards-v1!
    snap_day = "2026-12-22"
    snapshot = {
        "date": snap_day,
        "source": "eastmoney",
        "benchmark": 0.5,
        "count": 2,
        "warnings": [],
        "stocks": {
            "600000": {"name": "浦发银行", "industry": "银行", "change": 1.2, "amount": 100000.0, "turnover": 1.5, "close": 10.0},
            "000001": {"name": "平安银行", "industry": "银行", "change": -0.3, "amount": 80000.0, "turnover": 1.1, "close": 12.0},
        },
        "concepts": {},
        "up": {},
        "down": {},
        "zb": {},
        "ranks": {},
        "board_quotes": [
            {"code": "BK0475", "kind": "industry", "name": "银行", "change": 0.45, "amount": 180000.0, "turnover": 1.3, "members": ["600000", "000001"]},
        ],
    }
    heat.save(snapshot)

    mapping, note, src_date = read_industry_snapshot_from_heat_parquet(heat.path(snap_day))
    assert src_date == snap_day
    assert mapping["600000"]["industry_name"] == "银行"
    assert mapping["000001"]["industry_name"] == "银行"
    assert note is not None

    settings = _settings(tmp_path / "ind_real")
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    _seed_security_and_bars(db, ["600000", "000001"], [date(2026, 12, 22), date(2026, 12, 23)])

    svc = IndustrySnapshotService(db, cache_dir=cache)
    # Matching date succeeds!
    ok = svc.refresh(as_of=date(2026, 12, 22), source="local")
    assert ok["matched_securities"] == 2
    assert ok["source_date"] == snap_day

    # Requesting a newer date with only stale local snapshot MUST fail (forbid impersonation)!
    with pytest.raises(ValueError, match="禁止旧快照冒充当日数据"):
        svc.refresh(as_of=date(2026, 12, 23), source="local")


def test_round1_p0_5_archive_audit_uses_trading_calendar_scope(tmp_path: Path) -> None:
    settings = _settings(tmp_path / "aud_cal")
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    today = datetime.now().date()
    # Seed 5 recent open trading days (ending yesterday so all are due!).
    open_days = [today - timedelta(days=i) for i in range(5, 0, -1)]
    with db.connect() as conn:
        for idx, d in enumerate(open_days):
            prev_d = open_days[idx - 1] if idx > 0 else None
            conn.execute(
                """INSERT INTO trading_calendar (exchange, trade_date, is_open, previous_open_date, session_no, source, source_batch_id)
                   VALUES ('SSE', ?, TRUE, ?, ?, 'test', 'b0')""",
                [d, prev_d, idx + 1],
            )
    app = create_app(settings)
    with TestClient(app) as client:
        res = client.get("/api/v1/market-heat/quality/archive-audit?days=5")
        assert res.status_code == 200
        body = res.json()
        assert body["calendar_known"] is True
        # No archive files exist -> MUST report ALL 5 open trading days as missing!
        assert body["checked_days"] == 5
        assert body["summary"]["missing"] == 5


def test_round1_p1_1_cross_source_dedup_and_force_semantics(tmp_path: Path) -> None:
    settings = _settings(tmp_path / "dedup_r1")
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    tasks = OperationTaskRepository(db)
    audit = OperationAuditRepository(db)
    op_lock = ExclusiveOperationLock(settings.data_dir / ".operations.lock")
    from ai_quant_assistant.storage.operations import IncrementalSyncService

    as_of_day = date(2026, 12, 23)
    # Seed a completed standalone systemd IncrementalSyncService task on 2026-12-23.
    t = tasks.create("sync", spec={"as_of": as_of_day.isoformat()}, message="standalone")
    tasks.update(
        t["task_id"],
        status="succeeded",
        progress=100,
        result_json={
            "dataset": "incremental_sync",
            "status": "succeeded",
            "as_of": as_of_day.isoformat(),
            "scope": "full",
            "failed_datasets": [],
            "stages": {
                "daily_bar": {"status": "published"},
                "benchmark_daily_bar": {"status": "published"},
                "announcement": {"status": "published"},
                "financial_metric": {"status": "published"},
            },
        },
        completed_at=f"{as_of_day.isoformat()}T10:30:00+00:00",
    )

    class _NoCallSync:
        calls = 0

        def run(self, *, as_of, force=False):
            self.calls += 1
            return {"status": "succeeded", "task_id": "new"}

    sync_stub = _NoCallSync()
    svc = DailySyncScheduleService(database=db, tasks=tasks, audit=audit, sync_service=sync_stub)
    svc.update(enabled=True, run_time="16:00", cadence="weekdays", targets=["incremental_sync"], confirm=True)
    # Non-forced manual run MUST deduplicate against standalone systemd sync!
    assert svc.has_succeeded_dataset_today("incremental_sync", as_of_day) is True
    tm, _ = svc.request_manual_run(
        confirm=True,
        now=datetime(2026, 12, 23, 8, 5, tzinfo=UTC),
        targets=["incremental_sync"],
        force=False,
    )
    done = svc.run(tm["task_id"])
    assert sync_stub.calls == 0
    assert done["result"]["deduplicated_targets"] == ["incremental_sync"]

    # Standalone IncrementalSyncService with force=False also skips!
    inc = IncrementalSyncService(database=db, settings=settings, provider=None, tasks=tasks, operation_lock=op_lock)
    res_skip = inc.run(as_of=as_of_day, force=False)
    assert res_skip.get("deduplicated") is True


def test_round1_p1_2_intermediate_status_not_recovered(tmp_path: Path) -> None:
    settings = _settings(tmp_path / "mon_r1")
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    mon = PlatformMonitor(db, settings, OperationAlertRepository(db), OperationAuditRepository(db))
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO security_master (security_id, symbol, name, exchange, status, source, source_batch_id, updated_at)
               VALUES ('SEC.600000', '600000', '浦发', 'SSE', 'active', 'test', 'b0', CURRENT_TIMESTAMP)"""
        )
        conn.execute(
            """INSERT INTO sync_batch (batch_id, dataset, status, started_at, ended_at)
               VALUES ('b1', 'daily_bar', 'failed', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP),
                      ('b2', 'daily_bar', 'planned', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP),
                      ('b3', 'daily_bar', 'fetching', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"""
        )
        conn.execute(
            """INSERT INTO sync_partition (batch_id, partition_key, security_id, adjustment, start_date, end_date, status, error, updated_at)
               VALUES
                   ('b1', '600000:qfq:planned', 'SEC.600000', 'qfq', '2026-01-01', '2026-06-01', 'failed', 'timeout', '2026-12-20 10:00:00'),
                   ('b2', '600000:qfq:planned', 'SEC.600000', 'qfq', '2026-01-01', '2026-06-01', 'planned', NULL, '2026-12-21 10:00:00'),
                   ('b1', '600000:qfq:fetching', 'SEC.600000', 'qfq', '2026-01-01', '2026-06-01', 'failed', 'timeout', '2026-12-20 10:00:00'),
                   ('b3', '600000:qfq:fetching', 'SEC.600000', 'qfq', '2026-01-01', '2026-06-01', 'fetching', NULL, '2026-12-21 10:00:00')"""
        )
    q = mon.quality()
    assert q["active_failed_count"] == 2
    assert q["recovered_failed_count"] == 0


def test_round2_item1_backup_systemd_cli_and_retention_isolation(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    import sys

    from ai_quant_assistant.cli import main

    # 1. Default scheduled systemd backup unit MUST NOT pass --apply-retention.
    unit = (
        Path(__file__).resolve().parents[1] / "deploy/systemd/ai-quant-backup.service"
    ).read_text(encoding="utf-8")
    assert "--apply-retention" not in unit
    assert "ai-quant ops backup" in unit

    settings = _settings(tmp_path / "bkp_r2")
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    tasks = OperationTaskRepository(db)
    audit = OperationAuditRepository(db)
    op_lock = ExclusiveOperationLock(db.layout.root / ".operations.lock")
    backups = DatabaseBackupService(
        database=db,
        backup_dir=settings.resolved_backup_dir,
        tasks=tasks,
        operation_lock=op_lock,
        audit=audit,
    )

    # 2. apply_retention=True WITHOUT confirm/preview_token MUST NOT delete or fail backup!
    r1 = backups.run(apply_retention=True)
    assert r1["status"] == "succeeded"
    assert tasks.get(r1["task_id"])["status"] == "succeeded"
    assert r1["retention"]["status"] == "skipped_requires_confirmation"
    assert r1["retention"]["applied"] is False
    assert len(backups.list()) == 1

    # 3. apply_retention=True WITH bad preview_token -> retention fails, backup STILL succeeded!
    r2 = backups.run(apply_retention=True, confirm=True, preview_token="wrong-token")
    assert r2["status"] == "succeeded"
    assert tasks.get(r2["task_id"])["status"] == "succeeded"
    assert r2["retention"]["status"] == "failed"
    assert len(backups.list()) == 2

    # 4. Legacy CLI `ops backup --apply-retention` stays compatible, skips delete, backup succeeds.
    monkeypatch.setenv("AI_QUANT_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("AI_QUANT_DUCKDB_PATH", str(settings.duckdb_path))
    monkeypatch.setattr(sys, "argv", ["ai-quant", "ops", "backup", "--apply-retention"])
    main()
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["status"] == "succeeded"
    assert cli_out["retention"]["status"] == "skipped_requires_confirmation"
    assert len(backups.list()) == 3

    # 5. CLI `ops backup-prune --apply` without --confirm / --preview-token MUST exit non-zero.
    monkeypatch.setattr(sys, "argv", ["ai-quant", "ops", "backup-prune", "--apply"])
    with pytest.raises(SystemExit) as exc_info:
        main()
    assert exc_info.value.code != 0
    assert len(backups.list()) == 3


def test_round2_item2_backfill_exhausted_not_complete_and_structured_classification(
    tmp_path: Path,
) -> None:
    from fastapi.testclient import TestClient

    from ai_quant_assistant.api.app import create_app

    bf = HeatBackfillStore(tmp_path / "bf_r2")
    syms = ["600001", "600002", "600003", "600004"]
    bf.confirm_plan(
        symbols=syms,
        start_date="2026-01-01",
        end_date="2026-12-23",
        batch_size=10,
        max_symbol_retries=1,
    )

    def _exec(chunk, sd, ed):
        return {
            "rows_written": 10,
            # Structured 'suspended' MUST NOT be overridden by 'timeout' in reason text!
            "skipped": {
                "600001": {"classification": "suspended", "reason": "upstream timeout error"}
            },
            # Structured 'no_data' in failed dict MUST route to skipped (never retry queue)!
            "failed": {
                "600002": {"classification": "no_data", "error": "http 502 no data"},
                "600003": {"classification": "api_failure", "error": "upstream 502"},
            },
        }

    st = bf.run_next_batch(executor=_exec, max_batches=1)
    assert st["status"] == "partial"
    assert st["completed_count"] == 1
    assert st["skipped_count"] == 2
    assert st["skipped_reason_counts"] == {"suspended": 1, "no_data": 1}
    assert st["failed_count"] == 0
    assert st["exhausted_count"] == 1
    assert st["exhausted_symbols"] == ["600003"]

    # reconcile_covered with unrelated covered symbol MUST NOT turn exhausted into complete!
    rec, _ = bf.reconcile_covered({"600004"})
    assert rec["exhausted_count"] == 1
    assert rec["status"] == "partial"

    # API route MUST return status='partial' (NOT 'complete') when exhausted_count > 0!
    settings = _settings(tmp_path / "api_r2")
    app = create_app(settings=settings)
    app.state.breadth_backfill_executor = _exec
    route_bf = HeatBackfillStore(settings.cache_dir / "market-archive-v1")
    db = app.state.database
    db.initialize()
    with db.connect() as conn:
        for i, sym in enumerate(syms):
            conn.execute(
                """INSERT INTO security_master (security_id, symbol, name, exchange, status, list_date, source, source_batch_id, updated_at)
                   VALUES (?, ?, ?, 'SSE', 'active', '2020-01-01', 'test', 'b0', CURRENT_TIMESTAMP)""",
                [f"SEC.{sym}", sym, f"股{i}"],
            )
    # Use a client to preview plan window first, then seed exhausted checkpoint matching that window.
    client = TestClient(app)
    b_res = client.get("/api/v1/market-heat/breadth")
    assert b_res.status_code == 200
    plan = b_res.json()["backfill_plan"]
    route_bf.confirm_plan(
        symbols=syms,
        start_date=plan["window_start"],
        end_date=plan["window_end"],
        batch_size=10,
        target_days=plan["target_days"],
        mode="incremental",
        max_symbol_retries=1,
    )
    route_bf.run_next_batch(executor=_exec, max_batches=1)
    post = client.post(
        "/api/v1/market-heat/breadth/backfill",
        json={
            "confirm": True,
            "execute": True,
            "allow_network": True,
            "mode": "incremental",
            "batch_size": 10,
            "start_date": plan["window_start"],
            "end_date": plan["window_end"],
            "target_days": plan["target_days"],
        },
    )
    assert post.status_code == 200
    body = post.json()
    assert body["executed"] is False
    assert body["status"] == "partial"
    assert body["state"]["exhausted_count"] == 1
    assert "重试耗尽" in body["message"]


def test_round2_item3_force_propagates_and_partial_sync_does_not_skip_full(
    tmp_path: Path, monkeypatch
) -> None:
    from datetime import datetime as _dt

    from ai_quant_assistant.storage import operations as ops_mod
    from ai_quant_assistant.storage.daily_schedule import SHANGHAI

    settings = _settings(tmp_path / "force_r2")
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    tasks = OperationTaskRepository(db)
    audit = OperationAuditRepository(db)
    op_lock = ExclusiveOperationLock(db.layout.root / ".operations.lock")
    as_of_day = _dt.now(SHANGHAI).date()

    class _FakeProvider:
        name = "fake"

    # Stub stages inside IncrementalSyncService so we exercise real task/result/dedup persistence.
    def _fake_stage(self, name, fn, *args, **kwargs):
        return {"status": "published", "row_count": 1, "windows": {}}

    monkeypatch.setattr(ops_mod.IncrementalSyncService, "_run_stage", _fake_stage)
    monkeypatch.setattr(ops_mod.IncrementalSyncService, "_symbols", lambda self: ("600001", "600002"))
    monkeypatch.setattr(ops_mod.IncrementalSyncService, "_start_date", lambda *a, **kw: date(2026, 12, 1))

    real_inc = ops_mod.IncrementalSyncService(
        database=db, settings=settings, provider=_FakeProvider(), tasks=tasks, operation_lock=op_lock, audit=audit
    )
    sched = DailySyncScheduleService(
        database=db, tasks=tasks, audit=audit, sync_service=real_inc
    )
    sched.update(
        enabled=True,
        run_time="18:30",
        cadence="weekdays",
        targets=["incremental_sync"],
        confirm=True,
    )

    # 1. Partial-symbol sync succeeds -> MUST NOT suppress full-market incremental_sync!
    partial_res = real_inc.run(as_of=as_of_day, symbols=("600519",), force=False)
    assert partial_res["status"] == "succeeded"
    assert partial_res["scope"] == "partial"
    assert sched.has_succeeded_dataset_today("incremental_sync", as_of_day) is False

    # 2. First real schedule run executes full sync (not skipped by partial sync).
    run_now = _dt.now(SHANGHAI)
    tm1, _ = sched.request_manual_run(
        confirm=True, now=run_now, targets=["incremental_sync"], force=False
    )
    res1 = sched.run(tm1["task_id"])
    assert res1["status"] == "succeeded"
    assert res1["result"]["deduplicated_targets"] == []

    # Count full-scope succeeded sync tasks created (partial excluded -> 1).
    with db.connect(read_only=True) as conn:
        full_before = conn.execute(
            """SELECT COUNT(*) FROM operation_task
               WHERE task_type='sync' AND status='succeeded'
                 AND json_extract_string(result_json, '$.scope') = 'full'"""
        ).fetchone()[0]
    assert full_before == 1

    # 3. Non-forced schedule rerun skips due to full-market completion.
    tm2, _ = sched.request_manual_run(
        confirm=True, now=run_now, targets=["incremental_sync"], force=False
    )
    res2 = sched.run(tm2["task_id"])
    assert res2["result"]["deduplicated_targets"] == ["incremental_sync"]

    # 4. Forced schedule rerun MUST pass force=True to real IncrementalSyncService and execute again!
    tm3, _ = sched.request_manual_run(
        confirm=True, now=run_now, targets=["incremental_sync"], force=True
    )
    res3 = sched.run(tm3["task_id"])
    assert res3["status"] == "succeeded"
    assert res3["result"]["deduplicated_targets"] == []
    assert res3["result"]["force"] is True
    with db.connect(read_only=True) as conn:
        full_after = conn.execute(
            """SELECT COUNT(*) FROM operation_task
               WHERE task_type='sync' AND status='succeeded'
                 AND json_extract_string(result_json, '$.scope') = 'full'"""
        ).fetchone()[0]
    assert full_after == 2


def test_round2_item5_industry_snapshot_schedule_ui_and_roundtrip(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    html = (root / "src/ai_quant_assistant/web/templates/workbench.html").read_text(encoding="utf-8")
    js = (root / "src/ai_quant_assistant/web/static/workbench.js").read_text(encoding="utf-8")
    assert 'name="schedule-target" value="industry_snapshot"' in html
    assert "行业分类快照" in html
    assert 'industry_snapshot: "行业分类快照"' in js

    settings = _settings(tmp_path / "ind_sched_r2")
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    svc = DailySyncScheduleService(
        database=db, tasks=OperationTaskRepository(db), audit=OperationAuditRepository(db)
    )
    saved = svc.update(
        enabled=True,
        run_time="18:30",
        cadence="trading_days",
        targets=["market_heat", "industry_snapshot"],
        confirm=True,
    )
    assert "industry_snapshot" in saved["targets"]
    assert "industry_snapshot" in svc.get()["targets"]


def test_round3_backfill_final_state_consistency(tmp_path: Path) -> None:
    """Round-3: distinguish queue completion from real coverage & reconcile all 4 queues."""
    from fastapi.testclient import TestClient

    from ai_quant_assistant.api.app import create_app

    def _insert_real_bars(db: LocalDatabase, syms: list[str], days: list[date]) -> None:
        with db.connect() as conn:
            conn.execute(
                """INSERT INTO sync_batch (batch_id, dataset, status, started_at, ended_at)
                   VALUES ('ext-b1', 'daily_bar', 'published', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"""
            )
            for sym in syms:
                sec_id = f"SEC.{sym}"
                for d in days:
                    conn.execute(
                        """INSERT INTO daily_bar
                           (security_id, trade_date, adjustment, open, high, low, close, volume, amount, source_batch_id, quality_status)
                           VALUES (?, ?, 'qfq', 10.0, 10.5, 9.8, 10.2, 1000, 10200, 'ext-b1', 'published')""",
                        [sec_id, d],
                    )

    def _setup_app(name: str, syms: list[str], list_dates: dict[str, str] | None = None):
        s = _settings(tmp_path / name)
        app = create_app(settings=s)
        db = app.state.database
        db.initialize()
        days = [date(2026, 12, 14), date(2026, 12, 15), date(2026, 12, 16), date(2026, 12, 17), date(2026, 12, 18)]
        with db.connect() as conn:
            for idx, d in enumerate(days):
                prev_d = days[idx - 1] if idx > 0 else None
                conn.execute(
                    """INSERT INTO trading_calendar
                       (exchange, trade_date, is_open, previous_open_date, session_no, source, source_batch_id)
                       VALUES ('SSE', ?, TRUE, ?, ?, 'test', 'c0')""",
                    [d, prev_d, idx + 1],
                )
            for i, sym in enumerate(syms):
                ld = (list_dates or {}).get(sym, "2020-01-01")
                conn.execute(
                    """INSERT INTO security_master (security_id, symbol, name, exchange, status, list_date, source, source_batch_id, updated_at)
                       VALUES (?, ?, ?, 'SSE', 'active', ?, 'test', 'b0', CURRENT_TIMESTAMP)""",
                    [f"SEC.{sym}", sym, f"股{i}", ld],
                )
        bf = HeatBackfillStore(s.cache_dir / "market-archive-v1")
        return app, db, bf, days

    # Scenario 1: 1 succeeded (with real DB bars) + 1 no_data -> MUST NOT report complete or all covered!
    app1, db1, bf1, days1 = _setup_app("r3_nodata", ["600001", "600002"])

    def _exec_nodata(chunk, sd, ed):
        _insert_real_bars(db1, ["600001"], days1)
        return {
            "rows_written": 5,
            "skipped": {"600002": {"classification": "no_data", "reason": "空数据"}},
        }

    app1.state.breadth_backfill_executor = _exec_nodata
    with TestClient(app1) as client:
        req_base = {
            "confirm": True,
            "batch_size": 10,
            "start_date": "2026-12-14",
            "end_date": "2026-12-18",
            "target_days": 5,
            "mode": "incremental",
        }
        assert client.post("/api/v1/market-heat/breadth/backfill", json=req_base).status_code == 200
        r1 = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={**req_base, "execute": True, "allow_network": True},
        ).json()
        assert r1["status"] == "partial"
        assert r1["queue_done"] is True
        assert r1["all_covered"] is False
        assert r1["uncovered_security_count"] == 1
        assert r1["state"]["status"] == "partial"
        assert r1["state"]["completed_count"] == 1
        assert r1["state"]["skipped_count"] == 1
        assert "全部" not in r1["message"] and "已全部满足" not in r1["message"]
        # Re-executing when queue finished with no_data still MUST NOT claim all covered!
        r1_again = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={**req_base, "execute": True, "allow_network": True},
        ).json()
        assert r1_again["executed"] is False
        assert r1_again["status"] == "partial"
        assert r1_again["all_covered"] is False
        assert "尚未全部满足覆盖要求" in r1_again["message"]

    # Scenario 2: 1 succeeded + 1 new_ipo_insufficient -> MUST stay partial and not claim full coverage!
    app2, db2, bf2, days2 = _setup_app(
        "r3_ipo", ["600001", "600003"], list_dates={"600003": "2026-12-17"}
    )

    def _exec_ipo(chunk, sd, ed):
        _insert_real_bars(db2, ["600001"], days2)
        return {
            "rows_written": 5,
            "skipped": {
                "600003": {
                    "classification": "new_ipo_insufficient",
                    "reason": "新股上市时间不足",
                    "listing_days": 2,
                }
            },
        }

    app2.state.breadth_backfill_executor = _exec_ipo
    with TestClient(app2) as client:
        req_base = {
            "confirm": True,
            "batch_size": 10,
            "start_date": "2026-12-14",
            "end_date": "2026-12-18",
            "target_days": 5,
            "mode": "incremental",
        }
        client.post("/api/v1/market-heat/breadth/backfill", json=req_base)
        r2 = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={**req_base, "execute": True, "allow_network": True},
        ).json()
        assert r2["status"] == "partial"
        assert r2["queue_done"] is True
        assert r2["all_covered"] is False
        assert r2["state"]["skipped_reason_counts"] == {"new_ipo_insufficient": 1}

    # Scenario 3 & 4: Exhausted symbol (plus skipped/failed/pending) externally covered ->
    # reconcile_covered moves ALL into completed, clears anomaly records, and shows complete!
    app3, db3, bf3, days3 = _setup_app("r3_reconcile", ["600001", "600002", "600003"])
    bf3.confirm_plan(
        symbols=["600001", "600002", "600003"],
        start_date="2026-12-14",
        end_date="2026-12-18",
        batch_size=10,
        target_days=5,
        mode="incremental",
        max_symbol_retries=1,
    )
    bf3.run_next_batch(
        executor=lambda c, sd, ed: {
            "rows_written": 5,
            "skipped": {"600002": {"classification": "no_data", "reason": "空数据"}},
            "failed": {"600003": {"classification": "api_failure", "error": "upstream 502"}},
            "failed_partitions": {
                "600003:qfq:2026": {"symbol": "600003", "status": "failed", "error": "upstream 502"}
            },
        },
        max_batches=1,
    )
    pre = bf3.read()
    assert pre["status"] == "partial"
    assert pre["exhausted_symbols"] == ["600003"]
    assert pre["skipped_symbols"] == ["600002"]

    # External channel genuinely covers BOTH 600001, 600002 (was skipped), and 600003 (was exhausted)!
    _insert_real_bars(db3, ["600001", "600002", "600003"], days3)
    with TestClient(app3) as client:
        r_done = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={
                "confirm": True,
                "batch_size": 10,
                "start_date": "2026-12-14",
                "end_date": "2026-12-18",
                "target_days": 5,
                "mode": "incremental",
                "execute": True,
                "allow_network": True,
            },
        ).json()
        assert r_done["executed"] is False
        assert r_done["status"] == "complete"
        assert r_done["queue_done"] is True
        assert r_done["all_covered"] is True
        assert r_done["uncovered_security_count"] == 0
        assert r_done["skipped_covered_count"] == 2
        st_done = r_done["state"]
        assert st_done["status"] == "complete"
        assert st_done["completed_count"] == 3
        assert st_done["skipped_count"] == 0
        assert st_done["exhausted_count"] == 0
        assert st_done["failed_count"] == 0
        assert st_done["failed_partition_count"] == 0
        assert st_done["symbol_retry_counts"] == {}
        assert "全部 3 只证券已满足覆盖要求" in r_done["message"]


def test_round4_p1_partial_bar_coverage_sync_bg_and_reread(tmp_path: Path) -> None:
    """Round-4 P1: A=252d, B=251d with error-free sync MUST persist partial/all_covered=False."""
    import time
    from datetime import timedelta

    from fastapi.testclient import TestClient

    from ai_quant_assistant.api.app import create_app

    # Build 252 consecutive weekday trading days ending 2026-12-18.
    days: list[date] = []
    cur = date(2026, 12, 18)
    while len(days) < 252:
        if cur.weekday() < 5:
            days.append(cur)
        cur -= timedelta(days=1)
    days.reverse()
    start_s, end_s = days[0].isoformat(), days[-1].isoformat()

    s = _settings(tmp_path / "r4_252_251")
    app = create_app(settings=s)
    db = app.state.database
    db.initialize()
    with db.connect() as conn:
        cal_rows = [
            (d, days[i - 1] if i > 0 else None, i + 1) for i, d in enumerate(days)
        ]
        conn.executemany(
            """INSERT INTO trading_calendar
               (exchange, trade_date, is_open, previous_open_date, session_no, source, source_batch_id)
               VALUES ('SSE', ?, TRUE, ?, ?, 'test', 'c0')""",
            cal_rows,
        )
        conn.executemany(
            """INSERT INTO security_master
               (security_id, symbol, name, exchange, status, list_date, source, source_batch_id, updated_at)
               VALUES (?, ?, ?, 'SSE', 'active', '2020-01-01', 'test', 'b0', CURRENT_TIMESTAMP)""",
            [("SEC.600001", "600001", "股A"), ("SEC.600002", "600002", "股B")],
        )
        conn.execute(
            """INSERT INTO sync_batch (batch_id, dataset, status, started_at, ended_at)
               VALUES ('r4-b1', 'daily_bar', 'published', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"""
        )
        # Stock A: 252 days (full). Stock B: 251 days (missing days[0] -> uncovered!).
        bars = [
            ("SEC.600001", d, "qfq", 10.0, 10.5, 9.8, 10.2, 1000.0, 10200.0, "r4-b1", "published")
            for d in days
        ] + [
            ("SEC.600002", d, "qfq", 10.0, 10.5, 9.8, 10.2, 1000.0, 10200.0, "r4-b1", "published")
            for d in days[1:]
        ]
        conn.executemany(
            """INSERT INTO daily_bar
               (security_id, trade_date, adjustment, open, high, low, close, volume, amount, source_batch_id, quality_status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            bars,
        )

    # Executor reports zero errors even though B still has only 251 days in DB.
    app.state.breadth_backfill_executor = lambda chunk, sd, ed: {
        "rows_written": 503,
        "failed": {},
        "skipped": {},
    }
    req_base = {
        "confirm": True,
        "batch_size": 10,
        "start_date": start_s,
        "end_date": end_s,
        "target_days": 252,
        "mode": "incremental",
    }
    store_dir = s.cache_dir / "market-archive-v1"
    with TestClient(app) as client:
        assert client.post("/api/v1/market-heat/breadth/backfill", json=req_base).status_code == 200

        # 1. Single-batch sync execution.
        r_sync = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={**req_base, "execute": True, "allow_network": True},
        ).json()
        assert r_sync["status"] == "partial"
        assert r_sync["queue_done"] is True
        assert r_sync["all_covered"] is False
        assert r_sync["uncovered_security_count"] == 1
        assert r_sync["state"]["status"] == "partial"
        assert r_sync["state"]["queue_done"] is True
        assert r_sync["state"]["all_covered"] is False
        assert r_sync["state"]["uncovered_security_count"] == 1

        # Fresh disk reread MUST match (never complete / all_covered=True)!
        reread1 = HeatBackfillStore(store_dir).read()
        assert reread1["status"] == "partial"
        assert reread1["queue_done"] is True
        assert reread1["all_covered"] is False
        assert reread1["uncovered_security_count"] == 1

        # All GET endpoints MUST agree.
        g_bf = client.get("/api/v1/market-heat/breadth/backfill").json()
        assert g_bf["status"] == "partial"
        assert g_bf["queue_done"] is True
        assert g_bf["all_covered"] is False
        assert g_bf["uncovered_security_count"] == 1
        g_bg = client.get("/api/v1/market-heat/breadth/backfill/status").json()
        assert g_bg["state"]["status"] == "partial"
        assert g_bg["state"]["all_covered"] is False
        assert g_bg["state"]["uncovered_security_count"] == 1
        g_main = client.get(f"/api/v1/market-heat/breadth?day={end_s}").json()
        assert g_main["backfill_state"]["status"] == "partial"
        assert g_main["backfill_state"]["all_covered"] is False
        assert g_main["backfill_state"]["uncovered_security_count"] == 1

        # 2. Background execution with fresh plan -> MUST also persist partial/all_covered=False.
        assert client.post("/api/v1/market-heat/breadth/backfill", json=req_base).status_code == 200
        r_start = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={
                **req_base,
                "action": "start_background",
                "execute": True,
                "allow_network": True,
                "pause_seconds": 0.0,
            },
        )
        assert r_start.status_code == 200
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            bg_now = client.get("/api/v1/market-heat/breadth/backfill/status").json()
            if not bg_now["background_running"]:
                break
            time.sleep(0.05)
        assert bg_now["background_running"] is False
        assert bg_now["state"]["status"] == "partial"
        assert bg_now["state"]["queue_done"] is True
        assert bg_now["state"]["all_covered"] is False
        assert bg_now["state"]["uncovered_security_count"] == 1

        reread2 = HeatBackfillStore(store_dir).read()
        assert reread2["status"] == "partial"
        assert reread2["queue_done"] is True
        assert reread2["all_covered"] is False
        assert reread2["uncovered_security_count"] == 1

        # 3. Once stock B gets its missing 252nd bar, live GET + reconcile flip cleanly to complete.
        with db.connect() as conn:
            conn.execute(
                """INSERT INTO daily_bar
                   (security_id, trade_date, adjustment, open, high, low, close, volume, amount, source_batch_id, quality_status)
                   VALUES ('SEC.600002', ?, 'qfq', 10.0, 10.5, 9.8, 10.2, 1000.0, 10200.0, 'r4-b1', 'published')""",
                [days[0]],
            )
        g_done = client.get("/api/v1/market-heat/breadth/backfill").json()
        assert g_done["status"] == "complete"
        assert g_done["all_covered"] is True
        assert g_done["uncovered_security_count"] == 0
        persisted, _ = app.state.heat_backfill_store.reconcile_covered(
            {"600001", "600002"}, uncovered_count=0
        )
        assert persisted["status"] == "complete"
        assert persisted["all_covered"] is True
        assert persisted["uncovered_security_count"] == 0


def test_round4_p2_reconcile_covered_clears_retry_counts_for_all_queues(tmp_path: Path) -> None:
    """Round-4 P2: reconcile_covered MUST clear symbol_retry_counts for failed/skipped/exhausted/pending."""
    bf = HeatBackfillStore(tmp_path / "r4_p2")
    syms = ["600001", "600002", "600003", "600004"]
    bf.confirm_plan(
        symbols=syms,
        start_date="2026-01-01",
        end_date="2026-12-18",
        batch_size=10,
        target_days=252,
        mode="incremental",
        max_symbol_retries=3,
    )
    # Seed all 4 queues with lingering retry counts, classifications, and partitions.
    raw = bf._read_unlocked()
    raw["pending_symbols"] = ["600004"]
    raw["failed_symbols"] = {"600001": "upstream 502"}
    raw["skipped_symbols"] = {"600002": {"classification": "no_data", "reason": "empty"}}
    raw["exhausted_symbols"] = {
        "600003": {"classification": "api_failure", "error": "timeout (3/3)", "attempts": 3}
    }
    raw["symbol_retry_counts"] = {
        "600001": 2,
        "600002": 1,
        "600003": 3,
        "600004": 1,
    }
    raw["failed_classifications"] = {"600001": "api_failure", "600002": "no_data"}
    raw["failed_partitions"] = {
        "600001:qfq:2026": {"symbol": "600001", "status": "failed", "error": "502"},
        "600003:qfq:2026": {"symbol": "600003", "status": "failed", "error": "timeout"},
    }
    raw["status"] = "partial"
    bf._write_unlocked(raw)

    # First reconcile only 600001 (failed) & 600002 (skipped) while 600003/600004 remain.
    st1, n1 = bf.reconcile_covered({"600001", "600002"}, uncovered_count=2)
    assert n1 == 2
    assert st1["status"] == "partial"
    assert st1["all_covered"] is False
    assert "600001" not in st1["symbol_retry_counts"]
    assert "600002" not in st1["symbol_retry_counts"]
    assert st1["symbol_retry_counts"] == {"600003": 3, "600004": 1}
    assert "600001:qfq:2026" not in st1["failed_partitions"]

    # Then reconcile remaining 600003 (exhausted) & 600004 (pending).
    st2, n2 = bf.reconcile_covered({"600003", "600004"}, uncovered_count=0)
    assert n2 == 2
    assert st2["status"] == "complete"
    assert st2["queue_done"] is True
    assert st2["all_covered"] is True
    assert st2["completed_count"] == 4
    assert st2["symbol_retry_counts"] == {}
    assert st2["failed_partitions"] == {}
    assert st2["failed_count"] == 0
    assert st2["skipped_count"] == 0
    assert st2["exhausted_count"] == 0

    reread = HeatBackfillStore(tmp_path / "r4_p2").read()
    assert reread["symbol_retry_counts"] == {}
    assert reread["status"] == "complete"
    assert reread["all_covered"] is True


def test_round5_cross_window_checkpoint_preserved_and_resume(tmp_path: Path) -> None:
    """Round-5 P1: confirming a fully-covered different window MUST NOT clear old checkpoint."""
    from fastapi.testclient import TestClient

    from ai_quant_assistant.api.app import create_app

    w1 = [date(2026, 12, 7), date(2026, 12, 8), date(2026, 12, 9), date(2026, 12, 10), date(2026, 12, 11)]
    w2 = [date(2026, 12, 14), date(2026, 12, 15), date(2026, 12, 16), date(2026, 12, 17), date(2026, 12, 18)]
    all_days = w1 + w2

    s = _settings(tmp_path / "r5_xwin")
    app = create_app(settings=s)
    db = app.state.database
    db.initialize()
    with db.connect() as conn:
        conn.executemany(
            """INSERT INTO trading_calendar
               (exchange, trade_date, is_open, previous_open_date, session_no, source, source_batch_id)
               VALUES ('SSE', ?, TRUE, ?, ?, 'test', 'c0')""",
            [(d, all_days[i - 1] if i > 0 else None, i + 1) for i, d in enumerate(all_days)],
        )
        conn.executemany(
            """INSERT INTO security_master
               (security_id, symbol, name, exchange, status, list_date, source, source_batch_id, updated_at)
               VALUES (?, ?, ?, 'SSE', 'active', '2020-01-01', 'test', 'b0', CURRENT_TIMESTAMP)""",
            [("SEC.600001", "600001", "股A"), ("SEC.600002", "600002", "股B")],
        )
        conn.execute(
            """INSERT INTO sync_batch (batch_id, dataset, status, started_at, ended_at)
               VALUES ('r5-b1', 'daily_bar', 'published', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"""
        )
        # Window 1: 600001 full (5d), 600002 missing w1[0] (4d -> uncovered).
        # Window 2: BOTH 600001 and 600002 full (5d -> 0 uncovered!).
        bars = (
            [("SEC.600001", d, "qfq", 10.0, 10.5, 9.8, 10.2, 1000.0, 10200.0, "r5-b1", "published") for d in all_days]
            + [("SEC.600002", d, "qfq", 10.0, 10.5, 9.8, 10.2, 1000.0, 10200.0, "r5-b1", "published") for d in w1[1:] + w2]
        )
        conn.executemany(
            """INSERT INTO daily_bar
               (security_id, trade_date, adjustment, open, high, low, close, volume, amount, source_batch_id, quality_status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            bars,
        )

    attempt = {"n": 0}
    retried_chunks: list[list[str]] = []

    def _exec(chunk, sd, ed):
        attempt["n"] += 1
        retried_chunks.append(list(chunk))
        if attempt["n"] == 1:
            return {"rows_written": 0, "failed": {"600002": "upstream 502"}, "skipped": {}}
        with db.connect() as conn:
            conn.execute(
                """INSERT INTO daily_bar
                   (security_id, trade_date, adjustment, open, high, low, close, volume, amount, source_batch_id, quality_status)
                   VALUES ('SEC.600002', ?, 'qfq', 10.0, 10.5, 9.8, 10.2, 1000.0, 10200.0, 'r5-b1', 'published')""",
                [w1[0]],
            )
        return {"rows_written": 1, "failed": {}, "skipped": {}}

    app.state.breadth_backfill_executor = _exec
    store_dir = s.cache_dir / "market-archive-v1"
    w1_req = {
        "confirm": True,
        "batch_size": 10,
        "start_date": w1[0].isoformat(),
        "end_date": w1[-1].isoformat(),
        "target_days": 5,
        "mode": "incremental",
    }
    w2_req = {
        "confirm": True,
        "batch_size": 10,
        "start_date": w2[0].isoformat(),
        "end_date": w2[-1].isoformat(),
        "target_days": 5,
        "mode": "incremental",
    }

    with TestClient(app) as client:
        # 1. Confirm Window 1 and fail 600002 once -> partial checkpoint with retry_counts={"600002": 1}.
        assert client.post("/api/v1/market-heat/breadth/backfill", json=w1_req).status_code == 200
        r1 = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={**w1_req, "execute": True, "allow_network": True},
        ).json()
        assert r1["status"] == "partial"
        assert r1["state"]["failed_symbols"] == ["600002"]
        assert r1["state"]["symbol_retry_counts"] == {"600002": 1}

        # 2. Confirm Window 2 (fully covered!) -> MUST preserve Window 1's checkpoint intact!
        r_w2 = client.post("/api/v1/market-heat/breadth/backfill", json=w2_req).json()
        assert r_w2["executed"] is False
        assert r_w2["checkpoint_preserved"] is True
        assert r_w2["skipped_covered_count"] == 0
        kept = HeatBackfillStore(store_dir).read()
        assert kept["start_date"] == w1[0].isoformat()
        assert kept["end_date"] == w1[-1].isoformat()
        assert kept["failed_symbols"] == ["600002"]
        assert kept["symbol_retry_counts"] == {"600002": 1}
        assert kept["status"] == "partial"

        # Direct storage call with mismatched window/target_days/mode MUST also be a no-op!
        noop_st, noop_n = HeatBackfillStore(store_dir).reconcile_covered(
            {"600001", "600002"},
            uncovered_count=0,
            start_date=w2[0].isoformat(),
            end_date=w2[-1].isoformat(),
            target_days=5,
            mode="incremental",
        )
        assert noop_n == 0
        assert noop_st["failed_symbols"] == ["600002"]
        assert noop_st["symbol_retry_counts"] == {"600002": 1}

        # 3. Return to Window 1 and retry -> resumes cleanly and clears symbol_retry_counts!
        r_resumed = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={**w1_req, "execute": True, "allow_network": True, "retry_only": True},
        ).json()
        assert retried_chunks == [["600002"], ["600002"]]
        assert r_resumed["status"] == "complete"
        assert r_resumed["all_covered"] is True
        assert r_resumed["state"]["failed_count"] == 0
        assert r_resumed["state"]["symbol_retry_counts"] == {}
        final_disk = HeatBackfillStore(store_dir).read()
        assert final_disk["status"] == "complete"
        assert final_disk["all_covered"] is True
        assert final_disk["symbol_retry_counts"] == {}


def test_round5_normal_retry_success_clears_symbol_retry_counts(tmp_path: Path) -> None:
    """Normal retry success inside run_next_batch MUST clear symbol_retry_counts."""
    bf = HeatBackfillStore(tmp_path / "r5_retry_clear")
    bf.confirm_plan(
        symbols=["600001", "600002"],
        start_date="2026-12-07",
        end_date="2026-12-11",
        batch_size=10,
        target_days=5,
        mode="incremental",
        max_symbol_retries=3,
    )
    st1 = bf.run_next_batch(
        executor=lambda c, sd, ed: {"rows_written": 5, "failed": {"600001": "upstream 502"}},
        max_batches=1,
    )
    assert st1["status"] == "partial"
    assert st1["failed_symbols"] == ["600001"]
    assert st1["symbol_retry_counts"] == {"600001": 1}

    st2 = bf.run_next_batch(
        executor=lambda c, sd, ed: {"rows_written": 5, "failed": {}},
        max_batches=1,
        retry_only=True,
    )
    assert st2["status"] == "complete"
    assert st2["completed_count"] == 2
    assert st2["failed_count"] == 0
    assert st2["symbol_retry_counts"] == {}
    assert HeatBackfillStore(tmp_path / "r5_retry_clear").read()["symbol_retry_counts"] == {}


def test_10c_fix_p0_1_strict_incremental_sync_dedup(tmp_path: Path, monkeypatch) -> None:
    """P0-1: security_master, single-stock, partial, other datasets, and skipped tasks must NOT suppress full incremental_sync."""
    from ai_quant_assistant.storage import operations as ops_mod

    settings = _settings(tmp_path / "p01_dedup")
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    tasks = OperationTaskRepository(db)
    audit = OperationAuditRepository(db)
    op_lock = ExclusiveOperationLock(settings.data_dir / ".operations.lock")
    as_of_day = date(2026, 12, 25)
    as_of_str = as_of_day.isoformat()

    def _seed_task(
        *,
        status: str,
        result_json: dict,
        spec: dict | None = None,
        completed_at: str | None = None,
    ) -> None:
        t = tasks.create("sync", spec=spec or {"as_of": as_of_str}, message="fixture")
        tasks.update(
            t["task_id"],
            status=status,
            progress=100,
            result_json=result_json,
            completed_at=completed_at or f"{as_of_str}T08:00:23+00:00",
        )

    full_stages = {
        "daily_bar": {"status": "published"},
        "benchmark_daily_bar": {"status": "published"},
        "announcement": {"status": "published"},
        "financial_metric": {"status": "published"},
    }

    # 1. security_master completed today (exact production failure mode on 2026-12-25)
    _seed_task(
        status="succeeded",
        spec={"as_of": as_of_str},
        result_json={"dataset": "security_master", "status": "succeeded", "as_of": as_of_str, "row_count": 5585},
    )
    # 2. Single-stock / partial sync (both via spec.symbols and scope='partial')
    _seed_task(
        status="succeeded",
        spec={"as_of": as_of_str, "symbols": ["600519"]},
        result_json={
            "dataset": "incremental_sync",
            "status": "succeeded",
            "as_of": as_of_str,
            "scope": "full",
            "failed_datasets": [],
            "stages": full_stages,
        },
    )
    _seed_task(
        status="succeeded",
        spec={"as_of": as_of_str},
        result_json={
            "dataset": "incremental_sync",
            "status": "succeeded",
            "as_of": as_of_str,
            "scope": "partial",
            "failed_datasets": [],
            "stages": full_stages,
        },
    )
    # 3. Partial success / failed dataset / stage not published
    _seed_task(
        status="failed",
        result_json={
            "dataset": "incremental_sync",
            "status": "partial",
            "as_of": as_of_str,
            "scope": "full",
            "failed_datasets": ["financial_metric"],
            "stages": {**full_stages, "financial_metric": {"status": "failed"}},
        },
    )
    _seed_task(
        status="succeeded",
        result_json={
            "dataset": "incremental_sync",
            "status": "succeeded",
            "as_of": as_of_str,
            "scope": "full",
            "failed_datasets": [],
            "stages": {**full_stages, "financial_metric": {"status": "partial"}},
        },
    )
    # 4. Other dataset without scope
    _seed_task(
        status="succeeded",
        result_json={"dataset": "heat_archive", "status": "succeeded", "as_of": as_of_str},
    )
    # 5. Deduplicated-only skip (must NOT snowball into another skip!)
    _seed_task(
        status="succeeded",
        result_json={
            "dataset": "daily_scheduled_sync",
            "status": "partial",
            "as_of": as_of_str,
            "succeeded_targets": ["security_master", "incremental_sync"],
            "partial_targets": ["market_heat"],
            "failed_targets": [],
            "deduplicated_targets": ["incremental_sync"],
        },
    )
    # 6. Legacy loose record without dataset/scope/stages
    _seed_task(
        status="succeeded",
        result_json={"status": "succeeded", "as_of": as_of_str},
    )

    class _FakeProvider:
        name = "fake"

    monkeypatch.setattr(
        ops_mod.IncrementalSyncService,
        "_run_stage",
        lambda self, name, fn, *a, **kw: {"status": "published", "row_count": 1, "windows": {}},
    )
    monkeypatch.setattr(ops_mod.IncrementalSyncService, "_symbols", lambda self: ("600001",))
    monkeypatch.setattr(
        ops_mod.IncrementalSyncService, "_start_date", lambda *a, **kw: date(2026, 12, 1)
    )

    class _StubSecMaster:
        def prepare(self, *, actor="system"):
            t = tasks.create("sync", spec={"as_of": "2026-12-27"}, message="sec")
            return t, True

        def run(self, task_id):
            tasks.update(
                task_id,
                status="succeeded",
                progress=100,
                result_json={"dataset": "security_master", "status": "succeeded", "as_of": "2026-12-27"},
                completed_at="2026-12-27T08:00:24+00:00",
            )
            return tasks.get(task_id)

    real_inc = ops_mod.IncrementalSyncService(
        database=db,
        settings=settings,
        provider=_FakeProvider(),
        tasks=tasks,
        operation_lock=op_lock,
        audit=audit,
    )
    sched = DailySyncScheduleService(
        database=db,
        tasks=tasks,
        audit=audit,
        sync_service=real_inc,
        security_master_service=_StubSecMaster(),
    )
    sched.update(
        enabled=True,
        run_time="16:00",
        cadence="every_day",
        targets=["security_master", "incremental_sync"],
        confirm=True,
    )

    # NONE of the non-qualifying rows above may trigger deduplication on either path!
    assert sched.has_succeeded_dataset_today("incremental_sync", as_of_day) is False

    # Running security_master followed by incremental_sync in the SAME schedule run MUST execute incremental_sync.
    tm1, _ = sched.request_manual_run(
        confirm=True,
        now=datetime(2026, 12, 25, 8, 5, tzinfo=UTC),
        targets=["security_master", "incremental_sync"],
        force=False,
    )
    res1 = sched.run(tm1["task_id"])
    assert res1["status"] == "succeeded"
    assert "incremental_sync" not in res1["result"]["deduplicated_targets"]
    assert res1["result"]["deduplicated_targets"] == ["security_master"]
    assert res1["result"]["stages"]["incremental_sync"].get("deduplicated") is False

    # Same-run fresh security_master -> incremental_sync on a clean date must also run incremental_sync.
    clean_day = date(2026, 12, 27)
    clean_str = clean_day.isoformat()
    _seed_task(
        status="succeeded",
        spec={"as_of": clean_str},
        result_json={"dataset": "security_master", "status": "succeeded", "as_of": clean_str},
        completed_at=f"{clean_str}T08:00:20+00:00",
    )
    assert sched.has_succeeded_dataset_today("incremental_sync", clean_day) is False
    tm_clean, _ = sched.request_manual_run(
        confirm=True,
        now=datetime(2026, 12, 27, 8, 5, tzinfo=UTC),
        targets=["security_master", "incremental_sync"],
        force=False,
    )
    res_clean = sched.run(tm_clean["task_id"])
    assert res_clean["status"] == "succeeded"
    assert res_clean["result"]["deduplicated_targets"] == []
    assert res_clean["result"]["stages"]["incremental_sync"].get("deduplicated") is False

    # Now a genuine full succeeded incremental_sync exists -> BOTH standalone AND schedule skip when force=False.
    assert sched.has_succeeded_dataset_today("incremental_sync", as_of_day) is True
    skip_standalone = real_inc.run(as_of=as_of_day, force=False)
    assert skip_standalone.get("deduplicated") is True

    # Verify daily_scheduled_sync with overall status='partial' (market_heat partial, incremental_sync genuinely succeeded)
    # still deduplicates standalone sync!
    _seed_task(
        status="failed",
        result_json={
            "dataset": "daily_scheduled_sync",
            "status": "partial",
            "as_of": "2026-12-26",
            "succeeded_targets": ["incremental_sync"],
            "partial_targets": ["market_heat"],
            "failed_targets": [],
            "deduplicated_targets": [],
        },
        completed_at="2026-12-26T08:05:00+00:00",
    )
    skip_from_partial_sched = real_inc.run(as_of=date(2026, 12, 26), force=False)
    assert skip_from_partial_sched.get("deduplicated") is True


def test_10c_fix_p1_1_benchmark_timeliness_csi300_published_sse(tmp_path: Path) -> None:
    """P1-1 (R2): Use real normalize_trading_calendar() open-day-only output with chain columns."""
    import pandas as pd

    from ai_quant_assistant.providers.normalization import normalize_trading_calendar

    settings = _settings(tmp_path / "p11_bm")
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    svc = DailySyncScheduleService(
        database=db,
        tasks=OperationTaskRepository(db),
        audit=OperationAuditRepository(db),
    )

    # Real normalize_trading_calendar emits ONLY open trading days across weekend (12-26/27) & holiday (12-25).
    cal_df = normalize_trading_calendar(
        pd.DataFrame({"date": ["2026-12-22", "2026-12-23", "2026-12-24", "2026-12-28"]}),
        source="eastmoney",
    )

    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO benchmark_master (benchmark_id, symbol, name, source, source_batch_id)
            VALUES ('INDEX.csi000300', 'csi000300', '沪深300', 'test', 'b0')
            """
        )
        # Published on 2026-12-22; rejected (unpublished) on 2026-12-23 must be ignored!
        conn.execute(
            """
            INSERT INTO benchmark_daily_bar (
                benchmark_id, trade_date, close, source, source_batch_id, quality_status
            ) VALUES
                ('INDEX.csi000300', '2026-12-22', 4005.0, 'test', 'b0', 'published'),
                ('INDEX.csi000300', '2026-12-23', 4010.0, 'test', 'b1', 'rejected')
            """
        )
        conn.executemany(
            """
            INSERT INTO trading_calendar (
                exchange, trade_date, is_open, previous_open_date, next_open_date, session_no, source, source_batch_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'b0')
            """,
            [
                (
                    row["exchange"],
                    row["trade_date"].date(),
                    bool(row["is_open"]),
                    row["previous_open_date"].date() if pd.notna(row["previous_open_date"]) else None,
                    row["next_open_date"].date() if pd.notna(row["next_open_date"]) else None,
                    int(row["session_no"]),
                    row["source"],
                )
                for _, row in cal_df.iterrows()
            ],
        )

    # All 3 exchanges seeded -> lag must be 2, NOT 6!
    bm_lag = svc.check_benchmark_timeliness(date(2026, 12, 24))
    assert bm_lag["symbol"] == "csi000300"
    assert bm_lag["latest_trade_date"] == "2026-12-22"
    assert bm_lag["lag_trading_days"] == 2
    assert bm_lag["timely"] is False

    # Normal same-day match -> lag=0, timely=True
    bm_ok = svc.check_benchmark_timeliness(date(2026, 12, 22))
    assert bm_ok["symbol"] == "csi000300"
    assert bm_ok["latest_trade_date"] == "2026-12-22"
    assert bm_ok["lag_trading_days"] == 0
    assert bm_ok["timely"] is True

    # Open-day-only calendar across holiday (12-25) & weekend (12-26/27) -> last_next=12-28 > as_of=12-27!
    bm_lag_over_holiday = svc.check_benchmark_timeliness(date(2026, 12, 27))
    assert bm_lag_over_holiday["lag_trading_days"] == 2
    assert bm_lag_over_holiday["timely"] is False

    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO benchmark_daily_bar (
                benchmark_id, trade_date, close, source, source_batch_id, quality_status
            ) VALUES ('INDEX.csi000300', '2026-12-24', 4020.0, 'test', 'b2', 'published')
            """
        )
    bm_holiday_ok = svc.check_benchmark_timeliness(date(2026, 12, 27))
    assert bm_holiday_ok["lag_trading_days"] == 0
    assert bm_holiday_ok["timely"] is True
    assert "休市" in bm_holiday_ok["note"]

    # Trailing coverage gap beyond last open day 2026-12-28 (next_open_date is NULL) -> None/False!
    bm_missing_tail = svc.check_benchmark_timeliness(date(2026, 12, 30))
    assert bm_missing_tail["lag_trading_days"] is None
    assert bm_missing_tail["timely"] is False
    assert "覆盖不足" in bm_missing_tail["note"]

    # Missing future open day referenced by last_next (delete 2026-12-28 while 12-24 points to 12-28) -> None/False!
    with db.connect() as conn:
        conn.execute("DELETE FROM trading_calendar WHERE exchange = 'SSE' AND trade_date = '2026-12-28'")
    bm_missing_next = svc.check_benchmark_timeliness(date(2026, 12, 29))
    assert bm_missing_next["lag_trading_days"] is None
    assert bm_missing_next["timely"] is False
    assert "中间缺失" in bm_missing_next["note"]

    # Middle gap (missing 2026-12-23 between 2026-12-22 and 2026-12-24) -> None/False!
    with db.connect() as conn:
        conn.execute("DELETE FROM benchmark_daily_bar WHERE trade_date = '2026-12-24'")
        conn.execute("DELETE FROM trading_calendar WHERE exchange = 'SSE' AND trade_date = '2026-12-23'")
    bm_mid_gap = svc.check_benchmark_timeliness(date(2026, 12, 24))
    assert bm_mid_gap["lag_trading_days"] is None
    assert bm_mid_gap["timely"] is False
    assert "断裂" in bm_mid_gap["note"]


def test_10c_fix_r1_p0_1_dedup_over_100_single_stock_syncs(tmp_path: Path) -> None:
    """P0-1 (R1): Earlier full succeeded sync MUST still dedup after >100 later single-stock syncs."""
    from ai_quant_assistant.storage import operations as ops_mod

    settings = _settings(tmp_path / "r1_dedup_120")
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    tasks = OperationTaskRepository(db)
    audit = OperationAuditRepository(db)
    op_lock = ExclusiveOperationLock(settings.data_dir / ".operations.lock")
    as_of_day = date(2026, 12, 25)
    as_of_str = as_of_day.isoformat()
    full_stages = {
        "daily_bar": {"status": "published"},
        "benchmark_daily_bar": {"status": "published"},
        "announcement": {"status": "published"},
        "financial_metric": {"status": "published"},
    }

    # 1 genuine full succeeded sync early in the day
    t_full = tasks.create("sync", spec={"as_of": as_of_str}, message="full")
    tasks.update(
        t_full["task_id"],
        status="succeeded",
        progress=100,
        result_json={
            "dataset": "incremental_sync",
            "status": "succeeded",
            "as_of": as_of_str,
            "scope": "full",
            "failed_datasets": [],
            "stages": full_stages,
        },
        completed_at=f"{as_of_str}T08:00:00+00:00",
    )

    # Followed by 120 single-stock syncs later the same day (bulk INSERT for speed)
    with db.connect() as conn:
        rows = [
            (
                f"task-single-{i:03d}",
                "sync",
                "succeeded",
                100,
                json.dumps({"as_of": as_of_str, "symbols": [f"60{i:04d}"]}),
                json.dumps(
                    {
                        "dataset": "incremental_sync",
                        "status": "succeeded",
                        "as_of": as_of_str,
                        "scope": "partial",
                        "failed_datasets": [],
                        "stages": full_stages,
                    }
                ),
                f"{as_of_str} 09:{i // 60:02d}:{i % 60:02d}+00:00",
            )
            for i in range(120)
        ]
        conn.executemany(
            """
            INSERT INTO operation_task (
                task_id, task_type, status, progress, spec_json, result_json, completed_at
            ) VALUES (?, ?, ?, ?, ?, ?, CAST(? AS TIMESTAMPTZ))
            """,
            rows,
        )

    sched = DailySyncScheduleService(database=db, tasks=tasks, audit=audit)
    assert sched.has_succeeded_dataset_today("incremental_sync", as_of_day) is True

    inc = ops_mod.IncrementalSyncService(
        database=db,
        settings=settings,
        provider=None,
        tasks=tasks,
        operation_lock=op_lock,
        audit=audit,
    )
    res_skip = inc.run(as_of=as_of_day, force=False)
    assert res_skip.get("deduplicated") is True


def test_10c_fix_r1_p1_2_merge_snapshots_timestamps(tmp_path: Path) -> None:
    """P1-2 (R1): HeatStore.repair_archive preserves original market_time and advances fetched_at/available_at."""
    from ai_quant_assistant.storage.market_heat import SHANGHAI, HeatStore

    store = HeatStore(tmp_path / "r1_merge_ts")
    base = {
        "date": "2026-12-24",
        "source": "东财数据中心",
        "benchmark": -0.5,
        "market_time": "2026-12-24T16:04:10+08:00",
        "fetched_at": "2026-12-24T16:04:35+08:00",
        "available_at": "2026-12-24T16:04:35+08:00",
        "stocks": {
            "000001": {
                "name": "平安银行",
                "amount": 1e8,
                "change": 0.0,
                "price": None,
                "turnover": None,
                "trade_status": "trading",
            }
        },
        "up": {},
        "up_meta": {},
        "down": {},
        "dt_meta": {},
        "zb": {},
        "yesterday_zt": {},
        "warnings": [],
    }
    v1_meta = store.archive.save_close(base)
    assert v1_meta["status"] == "partial"

    # Newer supplement fills close_price -> market_time MUST stay 12-24, fetched_at/available_at advance to 12-26!
    supplement = {
        "date": "2026-12-24",
        "market_time": "2026-12-26T10:00:00+08:00",
        "fetched_at": "2026-12-26T10:05:00+08:00",
        "available_at": "2026-12-26T10:06:00+08:00",
        "stocks": {
            "000001": {
                "price": 12.06,
                "turnover": 0.41,
            }
        },
        "warnings": [],
    }
    repaired = store.repair_archive("2026-12-24", snapshot_override=supplement)
    assert repaired["status"] == "complete"
    assert repaired["version"] == "v2"
    v2_meta = store.archive.read_meta("2026-12-24", "close")
    assert v2_meta["market_time"] == "2026-12-24T16:04:10+08:00"
    assert v2_meta["fetched_at"] == "2026-12-26T10:05:00+08:00"
    assert v2_meta["available_at"] == "2026-12-26T10:06:00+08:00"

    # Older local fallback must NOT rewind fetched_at/available_at backwards.
    merged_older = store._merge_snapshots(
        v2_meta | {"stocks": {}, "market_time": "2026-12-24T16:04:10+08:00"},
        {
            "fetched_at": "2026-12-24T16:00:00+08:00",
            "available_at": "2026-12-24T16:00:00+08:00",
        },
    )
    assert merged_older["fetched_at"] == "2026-12-26T10:05:00+08:00"
    assert merged_older["available_at"] == "2026-12-26T10:06:00+08:00"

    # R2/R3: Existing archive + missing, date-only, or invalid timestamps MUST NOT inherit old archive time & MUST warn.
    bad_ts_cases = [
        ("missing", {}),
        ("date_hyphen", {"fetched_at": "2026-12-24", "available_at": "2026-12-24"}),
        ("date_compact", {"fetched_at": "20261224", "available_at": "20261224"}),
        ("invalid", {"fetched_at": "not-a-date", "available_at": "2026-99-99"}),
    ]
    for label, ts_fields in bad_ts_cases:
        # Scenario A: existing archive present
        st_with = HeatStore(tmp_path / f"r3_with_{label}")
        st_with.archive.save_close(base)
        before_with = datetime.now(SHANGHAI).replace(microsecond=0)
        res_with = st_with.repair_archive(
            "2026-12-24",
            snapshot_override={
                "date": "2026-12-24",
                "market_time": "2026-12-26T10:00:00+08:00",
                "stocks": {"000001": {"price": 12.06, "turnover": 0.41}},
                **ts_fields,
            },
        )
        assert res_with["status"] == "complete"
        meta_with = st_with.archive.read_meta("2026-12-24", "close")
        assert meta_with["market_time"] == "2026-12-24T16:04:10+08:00"
        assert meta_with["fetched_at"] != "2026-12-24T16:04:35+08:00"
        assert meta_with["available_at"] != "2026-12-24T16:04:35+08:00"
        assert datetime.fromisoformat(meta_with["fetched_at"]) >= before_with
        assert datetime.fromisoformat(meta_with["available_at"]) >= before_with
        warns_with = meta_with.get("warnings") or []
        assert any("fetched_at" in w for w in warns_with)
        assert any("available_at" in w for w in warns_with)

        # Scenario B: no existing archive (base_archive is None)
        st_no = HeatStore(tmp_path / f"r3_no_{label}")
        before_no = datetime.now(SHANGHAI).replace(microsecond=0)
        res_no = st_no.repair_archive(
            "2026-12-24",
            snapshot_override={
                "date": "2026-12-24",
                "source": "补采源",
                "benchmark": -0.5,
                "market_time": "2026-12-24T15:00:00+08:00",
                "stocks": {
                    "000001": {
                        "name": "平安银行",
                        "amount": 1e8,
                        "change": 0.0,
                        "price": 12.06,
                        "turnover": 0.41,
                        "trade_status": "trading",
                    }
                },
                "up": {},
                "up_meta": {},
                "down": {},
                "dt_meta": {},
                "zb": {},
                "yesterday_zt": {},
                **ts_fields,
            },
        )
        assert res_no["status"] == "complete"
        meta_no = st_no.archive.read_meta("2026-12-24", "close")
        assert meta_no["market_time"] == "2026-12-24T15:00:00+08:00"
        assert datetime.fromisoformat(meta_no["fetched_at"]) >= before_no
        assert datetime.fromisoformat(meta_no["available_at"]) >= before_no
        warns_no = meta_no.get("warnings") or []
        assert any("fetched_at" in w for w in warns_no)
        assert any("available_at" in w for w in warns_no)

    # Confirm _parse_valid_iso rejects date-only forms directly
    assert HeatStore._parse_valid_iso("2026-12-24") is None
    assert HeatStore._parse_valid_iso("20261224") is None
    assert HeatStore._parse_valid_iso("2026-12-24T15:30:00+08:00") is not None






