from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Any
from uuid import uuid4

from ai_quant_assistant.config import Settings
from ai_quant_assistant.domain.models import (
    REPORT_TYPES,
    AnnouncementSyncSpec,
    BenchmarkSyncSpec,
    FinancialSyncSpec,
)
from ai_quant_assistant.storage.database import LocalDatabase
from ai_quant_assistant.storage.financial_sync_service import FinancialDataSyncService
from ai_quant_assistant.storage.monitoring import (
    OperationAlertRepository,
    OperationAuditRepository,
    PlatformMonitor,
)
from ai_quant_assistant.storage.research_sync_service import ResearchDatasetSyncService
from ai_quant_assistant.storage.task_repository import OperationTaskRepository

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows development fallback
    fcntl = None

logger = logging.getLogger(__name__)


def _accessible_regular_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


class ExclusiveOperationLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.local_lock = Lock()

    @contextmanager
    def hold(self) -> Iterator[None]:
        if not self.local_lock.acquire(blocking=False):
            raise RuntimeError("another synchronization, backup, or backtest is already running")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+", encoding="utf-8")
        try:
            if fcntl is not None:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise RuntimeError(
                        "another synchronization, backup, or backtest is already running"
                    ) from exc
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()
            self.local_lock.release()


INCREMENTAL_SYNC_DATASET = "incremental_sync"
INCREMENTAL_SYNC_STAGES = frozenset(
    {"daily_bar", "benchmark_daily_bar", "announcement", "financial_metric"}
)


def _decode_json_dict(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def is_succeeded_full_incremental_sync(
    result_payload: Any,
    spec_payload: Any,
    as_of_str: str,
    *,
    task_status: str = "succeeded",
) -> bool:
    """Strictly verify a task record proves a full incremental sync succeeded on `as_of_str`.

    Excludes `security_master`, single-stock/partial syncs, failed or partial datasets,
    other datasets, missing `as_of`/`scope`/`stages`, and deduplicated-only skips.
    """
    payload = _decode_json_dict(result_payload)
    if payload is None:
        return False
    if payload.get("as_of") != as_of_str:
        return False
    if payload.get("deduplicated") is True:
        return False

    spec = _decode_json_dict(spec_payload)
    if spec is not None:
        spec_symbols = spec.get("symbols")
        if isinstance(spec_symbols, (list, tuple)) and len(spec_symbols) > 0:
            return False

    dataset = payload.get("dataset")
    if dataset == "daily_scheduled_sync":
        if task_status not in ("succeeded", "failed"):
            return False
        if payload.get("status") not in ("succeeded", "partial"):
            return False
        succeeded_targets = payload.get("succeeded_targets") or []
        partial_targets = payload.get("partial_targets") or []
        failed_targets = payload.get("failed_targets") or []
        deduplicated_targets = payload.get("deduplicated_targets") or []
        return (
            INCREMENTAL_SYNC_DATASET in succeeded_targets
            and INCREMENTAL_SYNC_DATASET not in partial_targets
            and INCREMENTAL_SYNC_DATASET not in failed_targets
            and INCREMENTAL_SYNC_DATASET not in deduplicated_targets
        )

    if task_status != "succeeded":
        return False
    if payload.get("status") != "succeeded":
        return False
    if dataset not in (None, INCREMENTAL_SYNC_DATASET):
        return False
    if payload.get("scope") != "full":
        return False
    if payload.get("failed_datasets"):
        return False
    stages = payload.get("stages")
    if not isinstance(stages, dict) or not INCREMENTAL_SYNC_STAGES.issubset(stages.keys()):
        return False
    for stage_name in INCREMENTAL_SYNC_STAGES:
        stage = stages.get(stage_name)
        if not isinstance(stage, dict) or stage.get("status") not in {"published", "succeeded"}:
            return False
    return True


class IncrementalSyncService:
    def __init__(
        self,
        *,
        database: LocalDatabase,
        settings: Settings,
        provider: Any,
        tasks: OperationTaskRepository,
        operation_lock: ExclusiveOperationLock,
        audit: OperationAuditRepository | None = None,
    ) -> None:
        self.database = database
        self.settings = settings
        self.provider = provider
        self.tasks = tasks
        self.operation_lock = operation_lock
        self.audit = audit

    def run(
        self,
        *,
        as_of: date | None = None,
        task_id: str | None = None,
        owner_id: str | None = None,
        symbols: tuple[str, ...] | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        today = as_of or date.today()
        as_of_str = today.isoformat()
        if not force and task_id is None and symbols is None and self.database.path.is_file():
            try:
                with self.database.connect(read_only=True) as conn:
                    rows = conn.execute(
                        """
                        SELECT status, result_json, spec_json FROM operation_task
                        WHERE task_type = 'sync'
                          AND status IN ('succeeded', 'failed')
                          AND result_json IS NOT NULL
                          AND json_extract_string(result_json, '$.as_of') = ?
                          AND (
                              json_extract_string(result_json, '$.dataset') IN (?, 'daily_scheduled_sync')
                              OR json_extract_string(result_json, '$.dataset') IS NULL
                          )
                          AND COALESCE(json_extract_string(result_json, '$.scope'), '') != 'partial'
                        ORDER BY completed_at DESC
                        """,
                        [as_of_str, INCREMENTAL_SYNC_DATASET],
                    ).fetchall()
                for row_status, raw_result, raw_spec in rows:
                    if not is_succeeded_full_incremental_sync(
                        raw_result, raw_spec, as_of_str, task_status=str(row_status)
                    ):
                        continue
                    payload = _decode_json_dict(raw_result) or {}
                    if payload.get("dataset") == "daily_scheduled_sync":
                        return {
                            "status": "succeeded",
                            "deduplicated": True,
                            "as_of": as_of_str,
                            "message": "今日应用内调度已完成 incremental_sync，独立同步自动跳过（force=true 可强制重跑）",
                            "failed_datasets": [],
                        }
                    return {
                        "status": "succeeded",
                        "deduplicated": True,
                        "as_of": as_of_str,
                        "message": "今日已完成增量同步，自动跳过重复执行（force=true 可强制重跑）",
                        "failed_datasets": [],
                    }
            except Exception:  # noqa: BLE001
                logger.warning("dedup pre-check failed; continuing incremental sync", exc_info=True)
        task_spec: dict[str, Any] = {"as_of": as_of_str}
        if symbols is not None:
            task_spec["symbols"] = list(symbols)
        task = (
            self.tasks.get(task_id)
            if task_id is not None
            else self.tasks.create("sync", spec=task_spec, message="等待增量同步")
        )
        task_id = task["task_id"]
        progress_value = 1
        progress_message = "正在准备增量同步"
        if owner_id is None:
            self.tasks.update(
                task_id,
                status="running",
                progress=progress_value,
                message=progress_message,
                started_at=datetime.now(UTC).isoformat(),
            )
        elif not self.tasks.start(task_id, owner_id=owner_id, message=progress_message):
            raise RuntimeError("stock pool sync task was already claimed by another worker")
        heartbeat_stop = Event()

        def heartbeat() -> None:
            while not heartbeat_stop.wait(15):
                if owner_id is not None:
                    self.tasks.progress(
                        task_id,
                        owner_id=owner_id,
                        progress=progress_value,
                        message=progress_message,
                    )

        heartbeat_thread = Thread(target=heartbeat, daemon=True, name=f"heartbeat-{task_id}")
        if owner_id is not None:
            heartbeat_thread.start()

        def report(value: int, message: str) -> None:
            nonlocal progress_value, progress_message
            progress_value, progress_message = value, message
            if owner_id is None:
                self.tasks.update(task_id, progress=value, message=message)
            elif not self.tasks.progress(
                task_id, owner_id=owner_id, progress=value, message=message
            ):
                raise RuntimeError("stock pool sync task lease is no longer owned by this worker")
        result: dict[str, Any] | None = None
        try:
            with self.operation_lock.hold():
                self.database.initialize()
                selected_symbols = symbols or self._symbols()
                benchmark_start = self._start_date(
                    "published_benchmark_daily_bar",
                    "trade_date",
                    today,
                    self.settings.sync_lookback_days,
                )
                announcement_start = self._start_date(
                    "published_announcement",
                    "announcement_date",
                    today,
                    self.settings.sync_announcement_lookback_days,
                )
                financial_start = self._start_date(
                    "published_financial_report",
                    "report_period_end",
                    today,
                    self.settings.sync_financial_lookback_days,
                )
                research = ResearchDatasetSyncService(
                    database=self.database,
                    layout=self.database.layout,
                    provider=self.provider,
                    rate_limit_seconds=self.settings.data_sync_rate_limit_seconds,
                )
                financial = FinancialDataSyncService(
                    database=self.database,
                    layout=self.database.layout,
                    provider=self.provider,
                    rate_limit_seconds=self.settings.data_sync_rate_limit_seconds,
                )
                stages: dict[str, dict[str, Any]] = {}
                report(10, "按本地管理范围同步各股票历史缺口")
                stages["daily_bar"] = self._run_stage(
                    "daily_bar", self._managed_market_stage, today, symbols
                )
                report(35, "同步指数基准行情")
                stages["benchmark_daily_bar"] = self._run_stage(
                    "benchmark_daily_bar",
                    research.sync_benchmarks,
                    BenchmarkSyncSpec(
                        start_date=benchmark_start,
                        end_date=today,
                        symbols=(self.settings.sync_benchmark_symbol,),
                    ),
                )
                report(60, "同步上市公司公告")
                stages["announcement"] = self._run_stage(
                    "announcement",
                    research.sync_announcements,
                    AnnouncementSyncSpec(
                        start_date=announcement_start,
                        end_date=today,
                        symbols=selected_symbols,
                        report_types=REPORT_TYPES,
                    ),
                )
                report(80, "同步 Point-in-Time 财务指标")
                stages["financial_metric"] = self._run_stage(
                    "financial_metric",
                    financial.run,
                    FinancialSyncSpec(
                        start_date=financial_start,
                        end_date=today,
                        symbols=selected_symbols,
                    ),
                )
                # Every dataset publishes independently: one symbol's blocked
                # partition must not stop the remaining datasets from updating.
                failed_datasets = [
                    dataset
                    for dataset, stage in stages.items()
                    if stage.get("status") not in {"published", "succeeded"}
                ]
                all_stages_failed = len(failed_datasets) == len(stages)
                failure_detail = "; ".join(
                    self._stage_failure_detail(dataset, stages[dataset])
                    for dataset in failed_datasets
                )
                result = {
                    "dataset": INCREMENTAL_SYNC_DATASET,
                    "status": (
                        "failed" if all_stages_failed else "partial" if failed_datasets
                        else "succeeded"
                    ),
                    "task_id": task_id,
                    "as_of": today.isoformat(),
                    "scope": "partial" if symbols is not None else "full",
                    "symbols": list(selected_symbols),
                    "provider": self.provider.name,
                    "windows": {
                        "daily_bar": stages["daily_bar"].get("windows", {}),
                        "benchmark_daily_bar": benchmark_start.isoformat(),
                        "announcement": announcement_start.isoformat(),
                        "financial_metric": financial_start.isoformat(),
                    },
                    "stages": stages,
                    "failed_datasets": failed_datasets,
                }
                if all_stages_failed:
                    # A failed stage may still have published some partitions.
                    # Keep the full result even when all four stages have errors.
                    raise RuntimeError(
                        "全部同步阶段均有失败，已发布的数据予以保留：" + failure_detail
                    )
            if failed_datasets:
                message = "本次处理已结束，部分数据集存在失败分区；已发布的数据予以保留"
                if owner_id is None:
                    self.tasks.update(
                        task_id,
                        status="failed",
                        progress=100,
                        result_json=result,
                        message=message,
                        error=failure_detail,
                        completed_at=datetime.now(UTC).isoformat(),
                    )
                elif not self.tasks.fail(
                    task_id, owner_id=owner_id, message=message, error=failure_detail,
                    result=result, progress=100,
                ):
                    raise RuntimeError("stock pool sync task completion was fenced")
                if self.audit is not None:
                    self.audit.record(
                        "sync_completed",
                        outcome="warning",
                        object_type="operation_task",
                        object_id=task_id,
                        details={
                            "symbols": list(selected_symbols),
                            "failed_datasets": failed_datasets,
                        },
                    )
                return result
            if owner_id is None:
                self.tasks.update(
                    task_id,
                    status="succeeded",
                    progress=100,
                    message="全部数据集同步完成",
                    completed_at=datetime.now(UTC).isoformat(),
                    result_json=result,
                )
            elif not self.tasks.succeed(
                task_id,
                owner_id=owner_id,
                message="全部数据集同步完成",
                result=result,
            ):
                raise RuntimeError("stock pool sync task completion was fenced")
            if self.audit is not None:
                self.audit.record(
                    "sync_completed",
                    object_type="operation_task",
                    object_id=task_id,
                    details={"symbols": list(selected_symbols)},
                )
            return result
        except Exception as exc:
            logger.exception("incremental synchronization task %s failed", task_id)
            if owner_id is None:
                self.tasks.update(
                    task_id,
                    status="failed",
                    message="增量同步失败",
                    error=str(exc),
                    completed_at=datetime.now(UTC).isoformat(),
                    **({"result_json": result, "progress": 100} if result is not None else {}),
                )
            else:
                self.tasks.fail(
                    task_id,
                    owner_id=owner_id,
                    message="增量同步失败",
                    error=str(exc),
                    result=result,
                    progress=100 if result is not None else None,
                )
            if self.audit is not None:
                self.audit.record(
                    "sync_failed",
                    outcome="failure",
                    object_type="operation_task",
                    object_id=task_id,
                    details={"error": str(exc)},
                )
            raise
        finally:
            heartbeat_stop.set()
            if owner_id is not None:
                heartbeat_thread.join(timeout=1)

    def _managed_market_stage(self, today: date, symbols: tuple[str, ...] | None) -> dict[str, Any]:
        from ai_quant_assistant.providers.akshare_provider import AkShareProvider
        from ai_quant_assistant.storage.managed_stocks import ManagedStockService

        managed = ManagedStockService(
            self.database, self.settings,
            None if isinstance(self.provider, AkShareProvider) else lambda _: self.provider,
        )
        # Only price maintenance expands to the explicitly managed universe.
        # Announcement/financial scopes continue using the existing _symbols().
        selected = symbols if symbols is not None else managed.scheduled_symbols()
        tasks, errors, windows = [], [], {}
        for symbol in selected:
            with self.database.connect(read_only=True) as connection:
                row = connection.execute(
                    """SELECT m.target_start, m.revision, m.auto_update FROM managed_stock m
                       JOIN security_master s USING(security_id) WHERE s.symbol=?""", [symbol],
                ).fetchone()
            start = row[0] if row else date(2012, 1, 1)
            windows[symbol] = start.isoformat()
            try:
                task, created = managed.request(
                    symbol, start=start, end=today, expected_revision=row[1] if row else None,
                    confirm=True, auto_update=bool(row[2]) if row else False, actor="ops",
                )
                if created or task["status"] == "queued":
                    task = managed.run(task["task_id"])
                deadline = time.monotonic() + 30
                while task["status"] in {"queued", "running"} and time.monotonic() < deadline:
                    # Another worker may have claimed the same persisted task.
                    # Never duplicate the download or hold a DB connection here.
                    Event().wait(0.25)
                    task = managed.tasks.get(task["task_id"])
                    if task["status"] == "queued":
                        task = managed.run(task["task_id"])
                tasks.append(task["task_id"])
                if task["status"] != "succeeded":
                    errors.append({"symbol": symbol, "task_id": task["task_id"],
                                   "error": task.get("error") or "已有有效任务正在执行，请查看任务"})
            except (ValueError, RuntimeError) as exc:
                errors.append({"symbol": symbol, "error": str(exc)})
        return {"status": "failed" if errors else "published", "symbols": list(selected),
                "tasks": tasks, "errors": errors, "windows": windows}

    def _symbols(self) -> tuple[str, ...]:
        if self.settings.sync_symbols:
            return self.settings.sync_symbols
        # Refreshing the security directory must not silently expand the next
        # scheduled synchronization to every listed company.
        from ai_quant_assistant.storage.stock_pools import StockPoolService

        return tuple(StockPoolService(self.database).resolve()["resolved_symbols"])

    def _start_date(self, table: str, column: str, today: date, lookback_days: int) -> date:
        with self.database.connect(read_only=True) as connection:
            latest = connection.execute(f"SELECT MAX({column}) FROM {table}").fetchone()[0]
        anchor = min(latest, today) if latest is not None else today
        return anchor - timedelta(days=max(1, lookback_days))

    @staticmethod
    def _run_stage(
        dataset: str, action: Callable[..., dict[str, Any]], *arguments: Any
    ) -> dict[str, Any]:
        try:
            return action(*arguments)
        except Exception as exc:  # noqa: BLE001 - isolate one dataset from the others
            logger.exception("%s synchronization stage raised", dataset)
            return {"status": "failed", "errors": [{"error": str(exc)}]}

    @staticmethod
    def _stage_failure_detail(dataset: str, stage: dict[str, Any]) -> str:
        errors = stage.get("errors") or []
        if not errors:
            return f"{dataset}: status {stage.get('status')}"
        first = errors[0]
        message = first.get("error") if isinstance(first, dict) else str(first)
        return f"{dataset}: {len(errors)} failure(s) recorded, first: {message}"


def check_backfill_disk_budget(
    path: Path,
    *,
    estimated_disk_mb: float = 0.0,
    database_bytes: int = 0,
    min_free_mb: float = 1024.0,
    free_bytes_override: int | None = None,
) -> dict[str, Any]:
    """Evaluate free disk capacity before historical backfill starts."""
    target = Path(path)
    while not target.exists() and target != target.parent:
        target = target.parent
    usage = shutil.disk_usage(target)
    free_bytes = int(free_bytes_override if free_bytes_override is not None else usage.free)
    estimated_new_bytes = int(max(0.0, float(estimated_disk_mb)) * 1024 * 1024)
    safety_backup_bytes = int(max(0, database_bytes) + estimated_new_bytes)
    headroom_bytes = int(max(0.0, float(min_free_mb)) * 1024 * 1024)
    required_bytes = estimated_new_bytes + safety_backup_bytes + headroom_bytes
    ok = free_bytes >= required_bytes
    return {
        "ok": ok,
        "path": str(target),
        "total_bytes": int(usage.total),
        "free_bytes": free_bytes,
        "free_mb": round(free_bytes / (1024 * 1024), 1),
        "estimated_new_bytes": estimated_new_bytes,
        "safety_backup_bytes": safety_backup_bytes,
        "headroom_bytes": headroom_bytes,
        "required_bytes": required_bytes,
        "required_mb": round(required_bytes / (1024 * 1024), 1),
        "reason": None
        if ok
        else (
            f"磁盘可用空间不足：当前剩余 {free_bytes / (1024 * 1024):.1f} MB，"
            f"预计补齐与安全备份共需至少 {required_bytes / (1024 * 1024):.1f} MB；"
            "请先预览并清理旧备份或扩容磁盘。"
        ),
    }


class BackupPruneConflictError(RuntimeError):
    """Raised when backup preview state changed before applying a prune confirmation."""


class DatabaseBackupService:
    def __init__(
        self,
        *,
        database: LocalDatabase,
        backup_dir: Path,
        tasks: OperationTaskRepository,
        operation_lock: ExclusiveOperationLock,
        audit: OperationAuditRepository | None = None,
        retention_days: int = 30,
        minimum_count: int = 7,
    ) -> None:
        self.database = database
        self.backup_dir = backup_dir
        self.tasks = tasks
        self.operation_lock = operation_lock
        self.audit = audit
        self.retention_days = max(1, retention_days)
        self.minimum_count = max(1, minimum_count)

    def run(
        self,
        *,
        task_id: str | None = None,
        apply_retention: bool = False,
        confirm: bool = False,
        preview_token: str | None = None,
        keep_daily: int | None = None,
        keep_weekly: int | None = None,
        actor: str = "system",
    ) -> dict[str, Any]:
        task = (
            self.tasks.get(task_id)
            if task_id is not None
            else self.tasks.create("backup", message="等待数据库备份")
        )
        task_id = task["task_id"]
        self.tasks.update(
            task_id,
            status="running",
            progress=5,
            message="正在创建一致性备份",
            started_at=datetime.now(UTC).isoformat(),
        )
        try:
            with self.operation_lock.hold():
                self.database.initialize()
                self.tasks.update(task_id, progress=35, message="正在复制数据库文件")
                self.tasks.update(task_id, progress=70, message="正在验证备份完整性")
                backup = self._create_backup_file()
                result = {
                    "status": "succeeded",
                    "task_id": task_id,
                    **backup,
                }
            self.tasks.update(
                task_id,
                status="succeeded",
                progress=100,
                message="数据库备份完成",
                completed_at=datetime.now(UTC).isoformat(),
                result_json=result,
            )
            if self.audit is not None:
                self.audit.record(
                    "backup_created",
                    actor=actor,
                    object_type="database_backup",
                    object_id=result["backup_id"],
                    details={"size_bytes": result["size_bytes"]},
                )
        except Exception as exc:
            self.tasks.update(
                task_id,
                status="failed",
                message="数据库备份失败",
                error=str(exc),
                completed_at=datetime.now(UTC).isoformat(),
            )
            if self.audit is not None:
                self.audit.record(
                    "backup_failed", actor=actor, outcome="failure", details={"error": str(exc)}
                )
            raise
        if apply_retention:
            if not confirm or not preview_token:
                retention_info = {
                    "status": "skipped_requires_confirmation",
                    "dry_run": True,
                    "applied": False,
                    "error": (
                        "备份已创建成功；清理旧备份须先运行预览获取 preview_token "
                        "并提供 confirm=true，已跳过自动清理"
                    ),
                }
                if self.audit is not None:
                    self.audit.record(
                        "backup_retention_skipped",
                        actor=actor,
                        outcome="warning",
                        object_type="database_backup",
                        object_id=result["backup_id"],
                        details={"reason": "requires_preview_and_confirmation"},
                    )
                result["retention"] = retention_info
            else:
                try:
                    result["retention"] = self.prune(
                        dry_run=False,
                        confirm=True,
                        preview_token=preview_token,
                        keep_daily=keep_daily,
                        keep_weekly=keep_weekly,
                        actor=actor,
                    )
                except Exception as exc:  # noqa: BLE001
                    result["retention"] = {
                        "status": "failed",
                        "applied": False,
                        "error": str(exc),
                    }
                    if self.audit is not None:
                        self.audit.record(
                            "backup_retention_failed",
                            actor=actor,
                            outcome="warning",
                            object_type="database_backup",
                            object_id=result["backup_id"],
                            details={"error": str(exc)},
                        )
            self.tasks.update(task_id, result_json=result)
        return result

    def _create_backup_file(self) -> dict[str, Any]:
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        now = datetime.now(UTC)
        backup_id = f"backup-{now:%Y%m%dT%H%M%SZ}-{uuid4().hex[:8]}"
        target = self.backup_dir / f"{backup_id}.duckdb"
        temporary = self.backup_dir / f".{backup_id}.duckdb.tmp"
        try:
            # Keep checkpoint, copy, verification, publication, and catalog
            # registration inside one cross-process database-access fence.
            with self.database.exclusive_access():
                with self.database.connect() as connection:
                    connection.execute("CHECKPOINT")
                shutil.copy2(self.database.path, temporary)
                with self.database._duckdb().connect(str(temporary), read_only=True) as connection:
                    version = int(
                        connection.execute(
                            "SELECT COALESCE(MAX(version), 0) FROM schema_migrations"
                        ).fetchone()[0]
                    )
                with temporary.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                os.replace(temporary, target)
                size = target.stat().st_size
                backup = {
                    "backup_id": backup_id,
                    "backup_path": str(target),
                    "size_bytes": size,
                    "sha256": digest,
                    "schema_version": version,
                }
                self._record_backup(backup)
                return backup
        finally:
            temporary.unlink(missing_ok=True)

    def _record_backup(self, backup: dict[str, Any]) -> None:
        with self.database.connect() as connection:
            connection.execute(
                """
                INSERT INTO database_backup (
                    backup_id, database_path, backup_path, size_bytes, sha256
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (backup_id) DO NOTHING
                """,
                [
                    backup["backup_id"],
                    str(self.database.path),
                    backup["backup_path"],
                    backup["size_bytes"],
                    backup["sha256"],
                ],
            )

    def list(self, *, limit: int = 50, include_deleted: bool = False) -> list[dict[str, Any]]:
        if not self.database.path.is_file():
            return []
        condition = "" if include_deleted else "WHERE deleted_at IS NULL"
        with self.database.connect(read_only=True) as connection:
            rows = connection.execute(
                f"""
                SELECT backup_id, database_path, backup_path, size_bytes, sha256,
                       created_at, deleted_at, deletion_reason
                FROM database_backup
                {condition}
                ORDER BY created_at DESC
                LIMIT ?
                """,
                [max(1, min(limit, 200))],
            ).fetchall()
        return [
            {
                "backup_id": row[0],
                "database_path": row[1],
                "backup_path": row[2],
                "size_bytes": int(row[3]),
                "sha256": row[4],
                "created_at": row[5].astimezone(UTC).isoformat()
                if row[5].tzinfo is not None
                else row[5].replace(tzinfo=UTC).isoformat(),
                "exists": _accessible_regular_file(Path(row[2])),
                "deleted_at": row[6].isoformat() if row[6] else None,
                "deletion_reason": row[7],
            }
            for row in rows
        ]

    def get(self, backup_id: str) -> dict[str, Any]:
        matches = [item for item in self.list(limit=200) if item["backup_id"] == backup_id]
        if not matches:
            raise KeyError(backup_id)
        return matches[0]

    def verify(self, backup_id: str, *, actor: str = "system") -> dict[str, Any]:
        backup = self.get(backup_id)
        path = Path(backup["backup_path"])
        if path.is_symlink() or path.resolve().parent != self.backup_dir.resolve():
            raise ValueError("backup path must be a regular file inside the configured backup directory")
        if not path.is_file():
            raise FileNotFoundError(f"database backup file does not exist: {backup_id}")
        actual_size = path.stat().st_size
        with path.open("rb") as stream:
            actual_digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if actual_size != backup["size_bytes"] or actual_digest != backup["sha256"]:
            raise ValueError(f"database backup integrity verification failed: {backup_id}")
        with self.database._duckdb().connect(str(path), read_only=True) as connection:
            version = int(
                connection.execute(
                    "SELECT COALESCE(MAX(version), 0) FROM schema_migrations"
                ).fetchone()[0]
            )
        result = {
            "status": "verified",
            **backup,
            "schema_version": version,
            "verified_at": datetime.now(UTC).isoformat(),
        }
        if self.audit is not None:
            self.audit.record(
                "backup_verified",
                actor=actor,
                object_type="database_backup",
                object_id=backup_id,
            )
        return result

    @staticmethod
    def _dir_bytes(path: Path | None) -> int:
        if path is None or not path.exists():
            return 0
        total = 0
        for root, _, files in os.walk(path, followlinks=False):
            for name in files:
                fp = Path(root) / name
                try:
                    if not fp.is_symlink() and fp.is_file():
                        total += fp.stat().st_size
                except OSError:
                    continue
        return total

    def latest_verified_backup_id(self, *, strict: bool = False) -> str | None:
        """Return the newest existing backup explicitly recorded as verified in `operation_audit`.

        NEVER treats an unverified backup as verified. When `strict=True`, raises RuntimeError
        if the audit query fails so callers fail closed instead of deleting backups blindly.
        """
        backups = [b for b in self.list(limit=200) if b["exists"]]
        if not backups:
            return None
        existing_ids = {b["backup_id"] for b in backups}
        try:
            with self.database.connect(read_only=True) as connection:
                rows = connection.execute(
                    """
                    SELECT object_id FROM operation_audit
                    WHERE action = 'backup_verified' AND outcome = 'success'
                      AND object_type = 'database_backup' AND object_id IS NOT NULL
                    ORDER BY created_at DESC LIMIT 200
                    """
                ).fetchall()
        except Exception as exc:
            if strict:
                raise RuntimeError(f"无法查询备份校验记录，已禁止执行清理：{exc}") from exc
            return None
        for (bid,) in rows:
            if bid in existing_ids:
                return str(bid)
        return None

    def capacity_summary(
        self,
        *,
        cache_dir: Path | None = None,
        heat_backup_dir: Path | None = None,
    ) -> dict[str, Any]:
        target_dir = self.database.path.parent if self.database.path.parent.exists() else Path("/")
        usage = shutil.disk_usage(target_dir)
        wal_path = Path(f"{self.database.path}.wal")
        db_bytes = (self.database.path.stat().st_size if self.database.path.is_file() else 0) + (
            wal_path.stat().st_size if wal_path.is_file() else 0
        )
        cache_breakdown: dict[str, int] = {}
        cache_bytes = 0
        if cache_dir is not None and cache_dir.exists():
            for child in sorted(cache_dir.iterdir()):
                if child.is_symlink():
                    continue
                size = self._dir_bytes(child) if child.is_dir() else (child.stat().st_size if child.is_file() else 0)
                if size > 0:
                    cache_breakdown[child.name] = size
                    cache_bytes += size
        backups = self.list(limit=200)
        existing_backups = [b for b in backups if b["exists"]]
        backup_bytes = sum(int(b["size_bytes"]) for b in existing_backups)
        heat_backup_bytes = self._dir_bytes(heat_backup_dir)
        latest_verified = self.latest_verified_backup_id(strict=False)
        return {
            "disk": {
                "path": str(target_dir),
                "total_bytes": int(usage.total),
                "used_bytes": int(usage.used),
                "free_bytes": int(usage.free),
                "free_percent": round(usage.free * 100.0 / usage.total, 1) if usage.total else 0.0,
            },
            "database_bytes": int(db_bytes),
            "cache_bytes": int(cache_bytes),
            "cache_breakdown": cache_breakdown,
            "backup_count": len(existing_backups),
            "backup_bytes": int(backup_bytes),
            "heat_archive_backup_bytes": int(heat_backup_bytes),
            "latest_verified_backup_id": latest_verified,
            "latest_backup_id": existing_backups[0]["backup_id"] if existing_backups else None,
            "recommended_policy": {"keep_daily": 7, "keep_weekly": 4},
        }

    @staticmethod
    def _prune_preview_token(
        *,
        policy: str,
        keep_daily: int | None,
        keep_weekly: int | None,
        retention_days: int,
        minimum_count: int,
        verified_id: str | None,
        protected_ids: set[str],
        candidate_ids: list[str],
    ) -> str:
        payload = json.dumps(
            {
                "policy": policy,
                "keep_daily": keep_daily,
                "keep_weekly": keep_weekly,
                "retention_days": retention_days,
                "minimum_count": minimum_count,
                "verified_id": verified_id,
                "protected_ids": sorted(protected_ids),
                "candidate_ids": sorted(candidate_ids),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]

    def prune(
        self,
        *,
        dry_run: bool = True,
        confirm: bool = False,
        preview_token: str | None = None,
        keep_daily: int | None = None,
        keep_weekly: int | None = None,
        now: datetime | None = None,
        actor: str = "system",
    ) -> dict[str, Any]:
        reference = now or datetime.now(UTC)

        def _plan_unlocked() -> tuple[
            str, int | None, int | None, str | None, str | None, set[str], list[dict[str, Any]], list[dict[str, Any]], str
        ]:
            backups = self.list(limit=200)
            verified_id = self.latest_verified_backup_id(strict=not dry_run)
            newest_id = next((b["backup_id"] for b in backups if b["exists"]), None)
            protected_ids: set[str] = set()
            if verified_id:
                protected_ids.add(verified_id)
            if newest_id:
                protected_ids.add(newest_id)

            if keep_daily is not None or keep_weekly is not None:
                policy = "gfs"
                kd = max(1, int(keep_daily if keep_daily is not None else 7))
                kw = max(0, int(keep_weekly if keep_weekly is not None else 4))
                daily_seen: set[str] = set()
                weekly_seen: set[str] = set()
                for item in backups:
                    dt = datetime.fromisoformat(item["created_at"]).astimezone(UTC)
                    day_key = dt.date().isoformat()
                    iso = dt.isocalendar()
                    week_key = f"{iso.year}-W{iso.week:02d}"
                    if len(daily_seen) < kd and day_key not in daily_seen:
                        daily_seen.add(day_key)
                        protected_ids.add(item["backup_id"])
                    if len(weekly_seen) < kw and week_key not in weekly_seen:
                        weekly_seen.add(week_key)
                        protected_ids.add(item["backup_id"])
                candidates = [item for item in backups if item["backup_id"] not in protected_ids]
            else:
                policy = "age"
                kd = None
                kw = None
                for item in backups[: self.minimum_count]:
                    protected_ids.add(item["backup_id"])
                candidates = [
                    item
                    for item in backups[self.minimum_count :]
                    if item["backup_id"] not in protected_ids
                    and datetime.fromisoformat(item["created_at"])
                    <= reference - timedelta(days=self.retention_days)
                ]
            candidate_ids = [c["backup_id"] for c in candidates]
            kept = [item for item in backups if item["backup_id"] not in set(candidate_ids)]
            token = self._prune_preview_token(
                policy=policy,
                keep_daily=kd,
                keep_weekly=kw,
                retention_days=self.retention_days,
                minimum_count=self.minimum_count,
                verified_id=verified_id,
                protected_ids=protected_ids,
                candidate_ids=candidate_ids,
            )
            return policy, kd, kw, verified_id, newest_id, protected_ids, kept, candidates, token

        if not dry_run:
            if not confirm or not preview_token:
                raise ValueError("执行备份清理前必须先预览并完成二次确认（confirm=true 且携带 preview_token）")
            with self.operation_lock.hold():
                policy, kd, kw, verified_id, newest_id, protected_ids, kept_backups, candidates, current_token = _plan_unlocked()
                if preview_token != current_token:
                    raise BackupPruneConflictError(
                        "备份预览清单或受保护备份已发生变化，请重新预览并确认后再执行清理"
                    )
                reclaimable_bytes = sum(int(c["size_bytes"]) for c in candidates if c["exists"])
                removed: list[str] = []
                removed_bytes = 0
                for candidate in candidates:
                    path = Path(candidate["backup_path"])
                    if path.is_symlink() or path.resolve().parent != self.backup_dir.resolve():
                        raise ValueError("refusing to remove a backup outside the configured directory")
                    if not path.is_file():
                        continue
                    sz = path.stat().st_size
                    path.unlink()
                    with self.database.connect() as connection:
                        connection.execute(
                            """
                            UPDATE database_backup
                            SET deleted_at = CURRENT_TIMESTAMP, deletion_reason = ?
                            WHERE backup_id = ?
                            """,
                            [f"retention:{policy}", candidate["backup_id"]],
                        )
                    removed.append(candidate["backup_id"])
                    removed_bytes += sz
                if self.audit is not None and removed:
                    self.audit.record(
                        "backup_pruned",
                        actor=actor,
                        details={
                            "policy": policy,
                            "keep_daily": kd,
                            "keep_weekly": kw,
                            "removed_count": len(removed),
                            "removed_bytes": removed_bytes,
                            "backup_ids": removed,
                            "protected_verified_id": verified_id,
                            "latest_backup_id": newest_id,
                            "preview_token": current_token,
                        },
                    )
        else:
            policy, kd, kw, verified_id, newest_id, protected_ids, kept_backups, candidates, current_token = _plan_unlocked()
            reclaimable_bytes = sum(int(c["size_bytes"]) for c in candidates if c["exists"])
            removed = []
            removed_bytes = 0

        return {
            "status": "preview" if dry_run else "completed",
            "dry_run": dry_run,
            "policy": policy,
            "keep_daily": kd,
            "keep_weekly": kw,
            "retention_days": self.retention_days,
            "minimum_count": self.minimum_count,
            "preview_token": current_token,
            "protected_verified_backup_id": verified_id,
            "latest_backup_id": newest_id,
            "protected_backup_ids": sorted(protected_ids),
            "kept_count": len(kept_backups),
            "kept_backups": kept_backups,
            "candidate_count": len(candidates),
            "candidates": candidates,
            "reclaimable_bytes": int(reclaimable_bytes),
            "removed_count": len(removed),
            "removed_bytes": int(removed_bytes),
            "removed_backup_ids": removed,
        }

    def restore(
        self,
        backup_id: str,
        *,
        confirm_backup_id: str,
        actor: str = "system",
    ) -> dict[str, Any]:
        if not confirm_backup_id or confirm_backup_id != backup_id:
            raise ValueError("restore requires confirmation matching the exact backup ID")
        selected = self.verify(backup_id, actor=actor)
        temporary = self.database.path.parent / f".restore-{uuid4().hex}.duckdb.tmp"
        try:
            with self.operation_lock.hold():
                with self.database.exclusive_access():
                    self.verify(backup_id, actor=actor)
                    previous = self._create_backup_file()
                    shutil.copy2(selected["backup_path"], temporary)
                    with self.database._duckdb().connect(
                        str(temporary), read_only=True
                    ) as connection:
                        connection.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()
                    wal_path = Path(f"{self.database.path}.wal")
                    if wal_path.exists():
                        raise RuntimeError(
                            "database write-ahead log exists; stop active writers before restore"
                        )
                    os.replace(temporary, self.database.path)
                    migration = self.database.initialize()
                    self._record_backup(selected)
                    self._record_backup(previous)
            result = {
                "status": "restored",
                "backup_id": backup_id,
                "database_path": str(self.database.path),
                "pre_restore_backup": previous,
                "schema_version": migration["schema_version"],
                "restored_at": datetime.now(UTC).isoformat(),
            }
            if self.audit is not None:
                self.audit.record(
                    "backup_restored",
                    actor=actor,
                    object_type="database_backup",
                    object_id=backup_id,
                    details={"pre_restore_backup_id": previous["backup_id"]},
                )
            return result
        finally:
            temporary.unlink(missing_ok=True)

    def relocate(self, old_data_dir: Path, *, actor: str = "system") -> dict[str, Any]:
        old_root = old_data_dir.absolute()
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        updated: list[str] = []
        missing: list[str] = []
        with self.operation_lock.hold():
            for backup in self.list(limit=200):
                previous_path = Path(backup["backup_path"]).absolute()
                if not previous_path.is_relative_to(old_root):
                    continue
                relocated = self.backup_dir / previous_path.name
                if relocated.is_symlink() or not relocated.is_file():
                    missing.append(backup["backup_id"])
                    continue
                with self.database.connect() as connection:
                    connection.execute(
                        """
                        UPDATE database_backup
                        SET database_path = ?, backup_path = ?
                        WHERE backup_id = ?
                        """,
                        [str(self.database.path), str(relocated), backup["backup_id"]],
                    )
                updated.append(backup["backup_id"])
        result = {
            "status": "completed",
            "old_data_dir": str(old_root),
            "backup_dir": str(self.backup_dir),
            "updated_count": len(updated),
            "missing_count": len(missing),
            "updated_backup_ids": updated,
            "missing_backup_ids": missing,
        }
        if updated and self.audit is not None:
            self.audit.record("backup_paths_relocated", actor=actor, details=result)
        return result


class OperationsDashboard:
    def __init__(
        self,
        database: LocalDatabase,
        tasks: OperationTaskRepository,
        backups: DatabaseBackupService,
        alerts: OperationAlertRepository | None = None,
        audit: OperationAuditRepository | None = None,
        monitor: PlatformMonitor | None = None,
        schedule_service: Any | None = None,
    ) -> None:
        self.database = database
        self.tasks = tasks
        self.backups = backups
        self.alerts = alerts
        self.audit = audit
        self.monitor = monitor
        self.schedule_service = schedule_service

    def status(self) -> dict[str, Any]:
        database_status = self.database.status()
        schedule_payload = self.schedule_service.get() if self.schedule_service is not None else None
        if not database_status.get("initialized"):
            result = {"database": database_status, "datasets": [], "tasks": [], "backups": []}
            if schedule_payload is not None:
                result["schedule"] = schedule_payload
            return result
        with self.database.connect(read_only=True) as connection:
            rows = connection.execute(
                """
                SELECT dataset, status, started_at, ended_at, row_count, error
                FROM sync_batch
                QUALIFY ROW_NUMBER() OVER (
                    PARTITION BY dataset ORDER BY created_at DESC
                ) = 1
                ORDER BY dataset
                """
            ).fetchall()
        datasets = [
            {
                "dataset": row[0],
                "status": row[1],
                "started_at": row[2].replace(tzinfo=UTC).isoformat() if row[2] else None,
                "ended_at": row[3].replace(tzinfo=UTC).isoformat() if row[3] else None,
                "row_count": int(row[4]),
                "error": row[5],
            }
            for row in rows
        ]
        result = {
            "database": database_status,
            "datasets": datasets,
            "tasks": self.tasks.list(limit=20),
            "backups": self.backups.list(limit=10),
            "alerts": self.alerts.list(active_only=True, limit=20) if self.alerts else [],
            "audit": self.audit.list(limit=10) if self.audit else [],
            "quality": self.monitor.quality() if self.monitor else {},
        }
        if schedule_payload is not None:
            result["schedule"] = schedule_payload
        return result
