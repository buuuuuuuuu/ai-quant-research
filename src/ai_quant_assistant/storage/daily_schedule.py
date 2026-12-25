"""Persistent daily scheduled data update configuration, ticking, and runner."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from threading import Event, Thread
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from ai_quant_assistant.providers.gold_history import GoldHistory, GoldSourceError
from ai_quant_assistant.providers.market_heat import FeedError
from ai_quant_assistant.storage.database import LocalDatabase
from ai_quant_assistant.storage.market_heat import HeatStore
from ai_quant_assistant.storage.monitoring import OperationAuditRepository
from ai_quant_assistant.storage.operations import (
    INCREMENTAL_SYNC_DATASET,
    IncrementalSyncService,
    is_succeeded_full_incremental_sync,
)
from ai_quant_assistant.storage.security_master_refresh import SecurityMasterRefreshService
from ai_quant_assistant.storage.task_repository import OperationTaskRepository

logger = logging.getLogger(__name__)

SHANGHAI = ZoneInfo("Asia/Shanghai")
DEFAULT_TIMEZONE = "Asia/Shanghai"
DEFAULT_RUN_TIME = "18:30"
DEFAULT_CADENCE = "weekdays"
VALID_CADENCES = ("weekdays", "every_day", "trading_days")
CADENCE_LABELS: dict[str, str] = {
    "weekdays": "仅工作日（周一至周五）",
    "trading_days": "仅交易日（按本地交易日历）",
    "every_day": "每天（含周末）",
}
GRACE_WINDOW = timedelta(minutes=15)
LEASE_SECONDS = 3_600
RUN_TIME_PATTERN = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])$")

SCHEDULE_TARGETS: tuple[dict[str, str], ...] = (
    {
        "code": "incremental_sync",
        "label": "核心增量同步",
        "description": "同步已管理股票（开启自动更新）行情、指数基准、上市公司公告与财务指标。",
    },
    {
        "code": "market_heat",
        "label": "市场热度快照",
        "description": "采集东方财富当日收盘市场热度快照（建议将更新时间设在 15:30 之后）。",
    },
    {
        "code": "industry_snapshot",
        "label": "行业分类快照",
        "description": "按当日时点追加行业归属 observed_snapshot 快照（优先当日东财接口或同日板块成员，禁止旧快照冒充当日）。",
    },
    {
        "code": "market_vote",
        "label": "上证指数投票",
        "description": "百度股市通今日看涨和看跌票数，仅供参考。",
    },
    {
        "code": "market_forum",
        "label": "股吧抽样",
        "description": "仅限个人研究，最多抽样 20 只股票，存在样本偏差和站点限制。",
    },
    {
        "code": "gold_price",
        "label": "黄金走势",
        "description": "更新上海黄金交易所 Au99.99 日线收盘价。",
    },
    {
        "code": "security_master",
        "label": "证券主数据目录",
        "description": "更新 A 股证券代码与名称目录（不下载历史行情，不自动扩大同步范围）。",
    },
)
SCHEDULE_TARGET_LABELS: dict[str, str] = {
    item["code"]: item["label"] for item in SCHEDULE_TARGETS
}
SCHEDULE_TARGET_DISPLAY_ORDER: tuple[str, ...] = tuple(item["code"] for item in SCHEDULE_TARGETS)
SCHEDULE_TARGET_EXECUTION_ORDER: tuple[str, ...] = (
    "security_master",
    "incremental_sync",
    "market_heat",
    "industry_snapshot",
    "market_vote",
    "market_forum",
    "gold_price",
)
VALID_TARGET_CODES = frozenset(SCHEDULE_TARGET_DISPLAY_ORDER)


class DailySyncConflictError(RuntimeError):
    """Raised when optimistic revision check fails on schedule update."""


def _utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _iso_utc(dt: datetime | None) -> str | None:
    resolved = _utc(dt)
    return resolved.isoformat() if resolved is not None else None


def _iso_shanghai(dt: datetime | None) -> str | None:
    resolved = _utc(dt)
    return resolved.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M") if resolved is not None else None


def parse_run_time(run_time: str) -> tuple[int, int]:
    if not isinstance(run_time, str):
        raise ValueError("每日更新时间必须为 HH:MM 格式（例如 18:30）")
    match = RUN_TIME_PATTERN.fullmatch(run_time.strip())
    if match is None:
        raise ValueError("每日更新时间格式无效，请输入 00:00 至 23:59 的 24 小时制时间（如 18:30）")
    return int(match.group(1)), int(match.group(2))


def normalize_targets(targets: Sequence[str], *, enabled: bool) -> list[str]:
    if not isinstance(targets, (list, tuple)):
        raise ValueError("更新数据项必须为列表")
    cleaned = [str(item).strip() for item in targets if str(item).strip()]
    invalid = [item for item in cleaned if item not in VALID_TARGET_CODES]
    if invalid:
        raise ValueError(f"包含不支持的定时更新数据项：{', '.join(invalid)}")
    deduped = [code for code in SCHEDULE_TARGET_DISPLAY_ORDER if code in set(cleaned)]
    if (
        enabled
        and {"market_vote", "market_forum"}.intersection(deduped)
        and "market_heat" not in deduped
    ):
        raise ValueError("定时采集观点需要同时勾选市场热度快照")
    if enabled and not deduped:
        raise ValueError("开启每日定时更新时，请至少勾选 1 个数据项")
    return deduped


def compute_next_run_at(
    run_time: str,
    cadence: str,
    *,
    after: datetime,
    trading_days_lookup: Callable[[date], date | None] | None = None,
) -> datetime | None:
    """Return the next scheduled UTC datetime strictly after ``after``."""
    hour, minute = parse_run_time(run_time)
    if cadence not in VALID_CADENCES:
        raise ValueError(f"不支持的执行日策略：{cadence}")
    after_utc = _utc(after)
    assert after_utc is not None
    after_sh = after_utc.astimezone(SHANGHAI)
    candidate_date = after_sh.date()
    candidate_sh = datetime(
        candidate_date.year, candidate_date.month, candidate_date.day, hour, minute, tzinfo=SHANGHAI
    )
    if candidate_sh <= after_sh:
        candidate_date += timedelta(days=1)

    if cadence == "every_day":
        target_date = candidate_date
    elif cadence == "weekdays":
        target_date = candidate_date
        while target_date.weekday() >= 5:
            target_date += timedelta(days=1)
    else:
        if trading_days_lookup is None:
            return None
        target_date = trading_days_lookup(candidate_date)
        if target_date is None:
            return None

    return datetime(
        target_date.year, target_date.month, target_date.day, hour, minute, tzinfo=SHANGHAI
    ).astimezone(UTC)


class DailySyncScheduleService:
    """Persisted single daily schedule with atomic tick claiming and isolated target runs."""

    dataset = "daily_scheduled_sync"

    def __init__(
        self,
        *,
        database: LocalDatabase,
        tasks: OperationTaskRepository,
        sync_service: IncrementalSyncService | None = None,
        heat_store: HeatStore | None = None,
        gold_history: GoldHistory | None = None,
        security_master_service: SecurityMasterRefreshService | None = None,
        audit: OperationAuditRepository | None = None,
    ) -> None:
        self.database = database
        self.tasks = tasks
        self.sync_service = sync_service
        self.heat_store = heat_store
        self.gold_history = gold_history
        self.security_master_service = security_master_service
        self.audit = audit
        self.heartbeat_seconds = 15.0

    @staticmethod
    def _next_open_trading_day(connection: Any, start_day: date) -> date | None:
        row = connection.execute(
            """
            SELECT MIN(trade_date)
            FROM trading_calendar
            WHERE exchange = 'SSE' AND is_open AND trade_date >= ?
            """,
            [start_day],
        ).fetchone()
        if row is None or row[0] is None:
            return None
        value = row[0]
        return value if isinstance(value, date) else date.fromisoformat(str(value))

    @staticmethod
    def _has_schedule_table(connection: Any) -> bool:
        row = connection.execute(
            """
            SELECT 1 FROM information_schema.tables
            WHERE table_schema = 'main' AND table_name = 'daily_sync_schedule'
            """
        ).fetchone()
        return row is not None

    def _default_payload(self) -> dict[str, Any]:
        return {
            "enabled": False,
            "run_time": DEFAULT_RUN_TIME,
            "timezone": DEFAULT_TIMEZONE,
            "cadence": DEFAULT_CADENCE,
            "cadence_label": CADENCE_LABELS[DEFAULT_CADENCE],
            "targets": ["incremental_sync"],
            "next_run_at": None,
            "next_run_shanghai": None,
            "last_slot_key": None,
            "last_run_at": None,
            "last_run_shanghai": None,
            "last_task_id": None,
            "last_status": None,
            "last_error": None,
            "last_task": None,
            "revision": 0,
            "updated_by": None,
            "updated_at": None,
            "calendar_warning": None,
            "available_targets": [dict(item) for item in SCHEDULE_TARGETS],
        }

    def get(self, *, now: datetime | None = None) -> dict[str, Any]:
        """Read-only schedule lookup. Never initializes the database or starts network work."""
        if not self.database.path.is_file():
            return self._default_payload()
        reference = _utc(now) or datetime.now(UTC)
        with self.database.connect(read_only=True) as connection:
            if not self._has_schedule_table(connection):
                return self._default_payload()
            row = connection.execute(
                """
                SELECT enabled, run_time, timezone, cadence, targets_json,
                       next_run_at, last_slot_key, last_run_at, last_task_id,
                       last_status, last_error, revision, updated_by, updated_at
                FROM daily_sync_schedule
                WHERE schedule_id = 1
                """
            ).fetchone()
            if row is None:
                return self._default_payload()
            enabled = bool(row[0])
            run_time = str(row[1])
            timezone_name = str(row[2])
            cadence = str(row[3])
            targets = json.loads(row[4])
            next_run_at = _utc(row[5])
            last_slot_key = row[6]
            last_run_at = _utc(row[7])
            last_task_id = row[8]
            last_status = row[9]
            last_error = row[10]
            revision = int(row[11])
            updated_by = row[12]
            updated_at = _utc(row[13])

            calendar_warning: str | None = None
            if cadence == "trading_days":
                upcoming = compute_next_run_at(
                    run_time,
                    cadence,
                    after=reference,
                    trading_days_lookup=lambda day: self._next_open_trading_day(connection, day),
                )
                if upcoming is None:
                    calendar_warning = (
                        "本地交易日历尚未覆盖后续交易日，按“仅交易日”策略暂无法排期；"
                        "请先在数据管理同步交易日历，或切换为“仅工作日（周一至周五）”。"
                    )

            last_task = None
            if last_task_id:
                task_row = connection.execute(
                    """
                    SELECT task_id, status, progress, message, error,
                           result_json, created_at, started_at, completed_at
                    FROM operation_task
                    WHERE task_id = ?
                    """,
                    [last_task_id],
                ).fetchone()
                if task_row is not None:
                    last_task = {
                        "task_id": task_row[0],
                        "status": task_row[1],
                        "progress": int(task_row[2]),
                        "message": task_row[3],
                        "error": task_row[4],
                        "result": json.loads(task_row[5]) if task_row[5] else None,
                        "created_at": _iso_utc(task_row[6]),
                        "started_at": _iso_utc(task_row[7]),
                        "completed_at": _iso_utc(task_row[8]),
                    }

        return {
            "enabled": enabled,
            "run_time": run_time,
            "timezone": timezone_name,
            "cadence": cadence,
            "cadence_label": CADENCE_LABELS.get(cadence, cadence),
            "targets": targets,
            "next_run_at": _iso_utc(next_run_at),
            "next_run_shanghai": _iso_shanghai(next_run_at),
            "last_slot_key": last_slot_key,
            "last_run_at": _iso_utc(last_run_at),
            "last_run_shanghai": _iso_shanghai(last_run_at),
            "last_task_id": last_task_id,
            "last_status": last_status,
            "last_error": last_error,
            "last_task": last_task,
            "revision": revision,
            "updated_by": updated_by,
            "updated_at": _iso_utc(updated_at),
            "calendar_warning": calendar_warning,
            "available_targets": [dict(item) for item in SCHEDULE_TARGETS],
        }

    def update(
        self,
        *,
        enabled: bool,
        run_time: str,
        cadence: str = DEFAULT_CADENCE,
        targets: Sequence[str],
        confirm: bool,
        actor: str = "system",
        expected_revision: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        if type(enabled) is not bool:
            raise ValueError("enabled 必须为布尔值")
        if confirm is not True:
            raise ValueError("请勾选确认后再保存每日定时更新设置")
        hour, minute = parse_run_time(run_time)
        normalized_time = f"{hour:02d}:{minute:02d}"
        if cadence not in VALID_CADENCES:
            raise ValueError(f"不支持的执行日策略：{cadence}")
        normalized_targets = normalize_targets(targets, enabled=enabled)
        reference = _utc(now) or datetime.now(UTC)

        self.database.initialize()
        with self.database.connect() as connection:
            connection.execute("BEGIN TRANSACTION")
            try:
                existing = connection.execute(
                    "SELECT revision FROM daily_sync_schedule WHERE schedule_id = 1"
                ).fetchone()
                current_revision = int(existing[0]) if existing is not None else 0
                if expected_revision is not None and expected_revision != current_revision:
                    raise DailySyncConflictError(
                        f"定时更新配置已被其他窗口修改（当前版本 r{current_revision}），请刷新后重试"
                    )
                next_run_at = (
                    compute_next_run_at(
                        normalized_time,
                        cadence,
                        after=reference,
                        trading_days_lookup=lambda day: self._next_open_trading_day(
                            connection, day
                        ),
                    )
                    if enabled
                    else None
                )
                new_revision = current_revision + 1
                targets_json = json.dumps(normalized_targets, ensure_ascii=False)
                if existing is None:
                    connection.execute(
                        """
                        INSERT INTO daily_sync_schedule (
                            schedule_id, enabled, run_time, timezone, cadence,
                            targets_json, next_run_at, revision, updated_by, updated_at
                        ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                        """,
                        [
                            enabled,
                            normalized_time,
                            DEFAULT_TIMEZONE,
                            cadence,
                            targets_json,
                            next_run_at,
                            new_revision,
                            actor,
                        ],
                    )
                else:
                    connection.execute(
                        """
                        UPDATE daily_sync_schedule
                        SET enabled = ?, run_time = ?, timezone = ?, cadence = ?,
                            targets_json = ?, next_run_at = ?, revision = ?,
                            updated_by = ?, updated_at = CURRENT_TIMESTAMP
                        WHERE schedule_id = 1
                        """,
                        [
                            enabled,
                            normalized_time,
                            DEFAULT_TIMEZONE,
                            cadence,
                            targets_json,
                            next_run_at,
                            new_revision,
                            actor,
                        ],
                    )
                connection.execute(
                    """
                    INSERT INTO operation_audit (
                        event_id, action, actor, outcome, object_type, object_id, details_json
                    ) VALUES (?, 'daily_schedule_updated', ?, 'success', 'daily_sync_schedule', '1', ?)
                    """,
                    [
                        f"audit-{uuid4().hex}",
                        actor,
                        json.dumps(
                            {
                                "enabled": enabled,
                                "run_time": normalized_time,
                                "timezone": DEFAULT_TIMEZONE,
                                "cadence": cadence,
                                "targets": normalized_targets,
                                "next_run_at": _iso_utc(next_run_at),
                                "revision": new_revision,
                            },
                            ensure_ascii=False,
                        ),
                    ],
                )
                connection.execute("COMMIT")
            except Exception:
                connection.execute("ROLLBACK")
                raise
        return self.get(now=reference)

    def tick(self, *, now: datetime | None = None) -> dict[str, Any] | None:
        """Check whether the daily slot is due; atomically advance and enqueue or skip."""
        if not self.database.path.is_file():
            return None
        reference = _utc(now) or datetime.now(UTC)

        # Fast read-only pre-check to avoid write locks when nothing is due.
        with self.database.connect(read_only=True) as connection:
            if not self._has_schedule_table(connection):
                return None
            probe = connection.execute(
                "SELECT enabled, next_run_at FROM daily_sync_schedule WHERE schedule_id = 1"
            ).fetchone()
            if probe is None or not probe[0]:
                return None
            next_due = _utc(probe[1])
            if next_due is not None and next_due > reference:
                return None

        with self.database.connect() as connection:
            connection.execute("BEGIN TRANSACTION")
            try:
                row = connection.execute(
                    """
                    SELECT enabled, run_time, cadence, targets_json, next_run_at
                    FROM daily_sync_schedule
                    WHERE schedule_id = 1
                    """
                ).fetchone()
                if row is None or not row[0]:
                    connection.execute("COMMIT")
                    return None
                run_time = str(row[1])
                cadence = str(row[2])
                targets = json.loads(row[3])
                due_at = _utc(row[4])

                if due_at is None:
                    recomputed = compute_next_run_at(
                        run_time,
                        cadence,
                        after=reference,
                        trading_days_lookup=lambda day: self._next_open_trading_day(
                            connection, day
                        ),
                    )
                    if recomputed is not None:
                        connection.execute(
                            """
                            UPDATE daily_sync_schedule
                            SET next_run_at = ?, updated_at = CURRENT_TIMESTAMP
                            WHERE schedule_id = 1 AND enabled AND next_run_at IS NULL
                            """,
                            [recomputed],
                        )
                    connection.execute("COMMIT")
                    return None

                if due_at > reference:
                    connection.execute("COMMIT")
                    return None

                due_sh = due_at.astimezone(SHANGHAI)
                ref_sh = reference.astimezone(SHANGHAI)
                slot_date = due_sh.date().isoformat()
                slot_key = f"daily-sync:{slot_date}:{run_time}"
                upcoming = compute_next_run_at(
                    run_time,
                    cadence,
                    after=max(reference, due_at),
                    trading_days_lookup=lambda day: self._next_open_trading_day(connection, day),
                )
                is_missed = (reference - due_at > GRACE_WINDOW) or (ref_sh.date() != due_sh.date())
                if is_missed or not targets:
                    reason = (
                        "未勾选任何数据项，已跳过本次计划"
                        if not targets
                        else f"错过预定时间 {due_sh.strftime('%Y-%m-%d %H:%M')}（超过 15 分钟窗口），已顺延至下次计划"
                    )
                    claimed = connection.execute(
                        """
                        UPDATE daily_sync_schedule
                        SET next_run_at = ?, last_slot_key = ?, last_status = 'skipped',
                            last_error = ?, updated_at = CURRENT_TIMESTAMP
                        WHERE schedule_id = 1 AND enabled AND next_run_at = ?
                        RETURNING schedule_id
                        """,
                        [upcoming, slot_key, reason, due_at],
                    ).fetchone()
                    if claimed is None:
                        connection.execute("COMMIT")
                        return None
                    connection.execute(
                        """
                        INSERT INTO operation_audit (
                            event_id, action, actor, outcome, object_type, object_id, details_json
                        ) VALUES (?, 'daily_schedule_skipped', 'scheduler', 'warning', 'daily_sync_schedule', '1', ?)
                        """,
                        [
                            f"audit-{uuid4().hex}",
                            json.dumps(
                                {
                                    "slot_key": slot_key,
                                    "due_at": _iso_utc(due_at),
                                    "checked_at": _iso_utc(reference),
                                    "next_run_at": _iso_utc(upcoming),
                                    "reason": reason,
                                },
                                ensure_ascii=False,
                            ),
                        ],
                    )
                    connection.execute("COMMIT")
                    return {
                        "action": "skipped",
                        "slot_key": slot_key,
                        "reason": reason,
                        "next_run_at": _iso_utc(upcoming),
                    }

                claimed = connection.execute(
                    """
                    UPDATE daily_sync_schedule
                    SET next_run_at = ?, last_slot_key = ?, last_run_at = ?,
                        last_status = 'queued', last_error = NULL,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE schedule_id = 1 AND enabled AND next_run_at = ?
                    RETURNING schedule_id
                    """,
                    [upcoming, slot_key, reference, due_at],
                ).fetchone()
                if claimed is None:
                    connection.execute("COMMIT")
                    return None

                spec = {
                    "dataset": self.dataset,
                    "trigger": "schedule",
                    "actor": "scheduler",
                    "slot_key": slot_key,
                    "slot_date": slot_date,
                    "run_time": run_time,
                    "timezone": DEFAULT_TIMEZONE,
                    "targets": targets,
                }
                task, created = self.tasks.create_or_get_active(
                    "sync",
                    claim_key=slot_key,
                    spec=spec,
                    message=f"等待执行每日定时更新（{run_time}）",
                    stale_after_seconds=LEASE_SECONDS,
                    connection=connection,
                )
                connection.execute(
                    "UPDATE daily_sync_schedule SET last_task_id = ? WHERE schedule_id = 1",
                    [task["task_id"]],
                )
                connection.execute(
                    """
                    INSERT INTO operation_audit (
                        event_id, action, actor, outcome, object_type, object_id, details_json
                    ) VALUES (?, 'daily_schedule_triggered', 'scheduler', 'success', 'operation_task', ?, ?)
                    """,
                    [
                        f"audit-{uuid4().hex}",
                        task["task_id"],
                        json.dumps(
                            {
                                "slot_key": slot_key,
                                "targets": targets,
                                "reused": not created,
                                "next_run_at": _iso_utc(upcoming),
                            },
                            ensure_ascii=False,
                        ),
                    ],
                )
                connection.execute("COMMIT")
                return {
                    "action": "triggered",
                    "slot_key": slot_key,
                    "task": task,
                    "created": created,
                    "next_run_at": _iso_utc(upcoming),
                }
            except Exception:
                connection.execute("ROLLBACK")
                raise

    def has_succeeded_dataset_today(self, target_code: str, as_of: date) -> bool:
        """Return True if `target_code` already completed successfully on `as_of`.

        Checks BOTH `daily_scheduled_sync` (app scheduled + manual) AND standalone
        `IncrementalSyncService` (`systemd` `ai-quant ops sync`) task completions so the same
        dataset is never executed twice on the same trading day unless `force=True`.
        """
        if not self.database.path.is_file():
            return False
        as_of_str = as_of.isoformat()
        with self.database.connect(read_only=True) as connection:
            if target_code == INCREMENTAL_SYNC_DATASET:
                rows = connection.execute(
                    """
                    SELECT status, result_json, spec_json FROM operation_task
                    WHERE task_type = 'sync'
                      AND status IN ('succeeded', 'failed')
                      AND result_json IS NOT NULL
                      AND json_extract_string(result_json, '$.as_of') = ?
                      AND (
                          json_extract_string(result_json, '$.dataset') IN (?, ?)
                          OR json_extract_string(result_json, '$.dataset') IS NULL
                      )
                      AND COALESCE(json_extract_string(result_json, '$.scope'), '') != 'partial'
                    ORDER BY completed_at DESC
                    """,
                    [as_of_str, INCREMENTAL_SYNC_DATASET, self.dataset],
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT status, result_json, spec_json FROM operation_task
                    WHERE task_type = 'sync'
                      AND status IN ('succeeded', 'failed')
                      AND result_json IS NOT NULL
                      AND json_extract_string(result_json, '$.as_of') = ?
                      AND json_extract_string(result_json, '$.dataset') = ?
                    ORDER BY completed_at DESC
                    """,
                    [as_of_str, self.dataset],
                ).fetchall()
        for row_status, raw_result, raw_spec in rows:
            if target_code == INCREMENTAL_SYNC_DATASET:
                if is_succeeded_full_incremental_sync(
                    raw_result, raw_spec, as_of_str, task_status=str(row_status)
                ):
                    return True
                continue
            try:
                payload = json.loads(raw_result) if isinstance(raw_result, str) else raw_result
            except (TypeError, ValueError):
                continue
            if not isinstance(payload, dict) or payload.get("dataset") != self.dataset:
                continue
            if (
                target_code in (payload.get("succeeded_targets") or [])
                and target_code not in (payload.get("partial_targets") or [])
                and target_code not in (payload.get("failed_targets") or [])
                and target_code not in (payload.get("deduplicated_targets") or [])
            ):
                return True
        return False

    def check_benchmark_timeliness(
        self, as_of: date, *, benchmark_symbol: str | None = None
    ) -> dict[str, Any]:
        """Check whether CSI 300 published benchmark daily bars are up to date for `as_of`."""
        resolved_symbol = benchmark_symbol or (
            getattr(getattr(self.sync_service, "settings", None), "sync_benchmark_symbol", None)
            or "csi000300"
        )
        if not self.database.path.is_file():
            return {
                "symbol": resolved_symbol,
                "as_of": as_of.isoformat(),
                "latest_trade_date": None,
                "lag_trading_days": None,
                "timely": False,
                "note": "本地数据库尚未初始化，无法核查沪深300基准及时性。",
            }
        try:
            with self.database.connect(read_only=True) as connection:
                row = connection.execute(
                    """
                    SELECT MAX(b.trade_date)
                    FROM published_benchmark_daily_bar b
                    JOIN benchmark_master m ON m.benchmark_id = b.benchmark_id
                    WHERE m.symbol = ? AND b.trade_date <= ?
                    """,
                    [resolved_symbol, as_of],
                ).fetchone()
                latest = row[0] if row else None
                if latest is None:
                    return {
                        "symbol": resolved_symbol,
                        "as_of": as_of.isoformat(),
                        "latest_trade_date": None,
                        "lag_trading_days": None,
                        "timely": False,
                        "note": f"未找到 {resolved_symbol} 已发布行情记录。",
                    }
                if latest >= as_of:
                    lag_days: int | None = 0
                    coverage_note = f"沪深300基准已同步至 {latest.isoformat()}。"
                else:
                    cal_rows = connection.execute(
                        """
                        SELECT trade_date, previous_open_date, next_open_date, session_no
                        FROM trading_calendar
                        WHERE exchange = 'SSE' AND is_open = TRUE
                          AND trade_date >= ? AND trade_date <= ?
                        ORDER BY trade_date
                        """,
                        [latest, as_of],
                    ).fetchall()
                    if not cal_rows or cal_rows[0][0] != latest:
                        lag_days = None
                        coverage_note = (
                            f"沪深300基准最新已发布至 {latest.isoformat()}，"
                            f"但上交所交易日历缺少 {latest.isoformat()} 开市锚点记录，无法判断连续性与滞后天数。"
                        )
                    else:
                        contiguous = True
                        for idx in range(1, len(cal_rows)):
                            prev_tdate, _, prev_next, prev_sess = cal_rows[idx - 1]
                            tdate, prev_open, _, sess_no = cal_rows[idx]
                            prev_ok = prev_open is not None and prev_open == prev_tdate
                            next_ok = prev_next is not None and prev_next == tdate
                            sess_ok = (
                                sess_no is not None
                                and prev_sess is not None
                                and sess_no == prev_sess + 1
                            )
                            if not (prev_ok or next_ok or sess_ok):
                                contiguous = False
                                break
                            if prev_open is not None and prev_open != prev_tdate:
                                contiguous = False
                                break
                            if prev_next is not None and prev_next != tdate:
                                contiguous = False
                                break
                            if (
                                sess_no is not None
                                and prev_sess is not None
                                and sess_no != prev_sess + 1
                            ):
                                contiguous = False
                                break
                        if not contiguous:
                            lag_days = None
                            coverage_note = (
                                f"沪深300基准最新已发布至 {latest.isoformat()}，"
                                f"但上交所交易日历在 [{latest.isoformat()}, {as_of.isoformat()}] 区间存在"
                                "链条断裂或中间缺失，无法判断滞后天数。"
                            )
                        else:
                            last_tdate, _, last_next, _ = cal_rows[-1]
                            open_lag = len(cal_rows) - 1
                            if last_tdate == as_of:
                                lag_days = open_lag
                                coverage_note = (
                                    f"沪深300基准滞后至 {latest.isoformat()}（落后 {open_lag} 个上交所交易日）。"
                                )
                            elif last_next is not None and last_next > as_of:
                                lag_days = open_lag
                                coverage_note = (
                                    f"沪深300基准已同步至 {latest.isoformat()}"
                                    f"（截至 {as_of.isoformat()} 区间内均为休市日，下一开市日 {last_next.isoformat()}）。"
                                    if open_lag == 0
                                    else f"沪深300基准滞后至 {latest.isoformat()}（落后 {open_lag} 个上交所交易日）。"
                                )
                            elif last_next is not None and last_next <= as_of:
                                lag_days = None
                                coverage_note = (
                                    f"沪深300基准最新已发布至 {latest.isoformat()}，"
                                    f"但上交所交易日历缺少 {last_next.isoformat()} 记录（中间缺失），无法判断滞后天数。"
                                )
                            else:
                                closed_count = int(
                                    connection.execute(
                                        """
                                        SELECT COUNT(DISTINCT trade_date) FROM trading_calendar
                                        WHERE exchange = 'SSE' AND is_open = FALSE
                                          AND trade_date > ? AND trade_date <= ?
                                        """,
                                        [last_tdate, as_of],
                                    ).fetchone()[0]
                                )
                                if closed_count == (as_of - last_tdate).days:
                                    lag_days = open_lag
                                    coverage_note = (
                                        f"沪深300基准已同步至 {latest.isoformat()}"
                                        f"（截至 {as_of.isoformat()} 区间内均为休市日）。"
                                        if open_lag == 0
                                        else f"沪深300基准滞后至 {latest.isoformat()}（落后 {open_lag} 个上交所交易日）。"
                                    )
                                else:
                                    lag_days = None
                                    coverage_note = (
                                        f"沪深300基准最新已发布至 {latest.isoformat()}，"
                                        f"但上交所交易日历末端仅覆盖至 {last_tdate.isoformat()}（覆盖不足），"
                                        f"无法判断 {as_of.isoformat()} 是否为休市日或缺失交易日。"
                                    )
        except Exception as exc:  # noqa: BLE001
            return {
                "symbol": resolved_symbol,
                "as_of": as_of.isoformat(),
                "latest_trade_date": None,
                "lag_trading_days": None,
                "timely": False,
                "note": f"核查沪深300基准失败：{exc}",
            }
        timely = lag_days == 0
        return {
            "symbol": resolved_symbol,
            "as_of": as_of.isoformat(),
            "latest_trade_date": latest.isoformat() if hasattr(latest, "isoformat") else str(latest),
            "lag_trading_days": lag_days,
            "timely": timely,
            "note": coverage_note,
        }

    def request_manual_run(
        self,
        *,
        confirm: bool,
        actor: str = "system",
        now: datetime | None = None,
        targets: Sequence[str] | None = None,
        force: bool = False,
    ) -> tuple[dict[str, Any], bool]:
        if confirm is not True:
            raise ValueError("请先确认按已保存配置立即执行数据更新")
        reference = _utc(now) or datetime.now(UTC)
        ref_sh = reference.astimezone(SHANGHAI)
        schedule = self.get(now=reference)
        chosen = targets if targets is not None else schedule["targets"]
        normalized = normalize_targets(chosen, enabled=True)
        self.database.initialize()
        claim_key = f"daily-sync-manual:{uuid4().hex}"
        spec = {
            "dataset": self.dataset,
            "trigger": "manual",
            "actor": actor,
            "slot_key": None,
            "slot_date": ref_sh.date().isoformat(),
            "run_time": schedule["run_time"],
            "timezone": DEFAULT_TIMEZONE,
            "targets": normalized,
            "force": bool(force),
        }
        with self.database.connect() as connection:
            connection.execute("BEGIN TRANSACTION")
            try:
                task, created = self.tasks.create_or_get_active(
                    "sync",
                    claim_key=claim_key,
                    spec=spec,
                    message="等待执行定时更新任务（手动触发）",
                    stale_after_seconds=LEASE_SECONDS,
                    connection=connection,
                )
                existing = connection.execute(
                    "SELECT 1 FROM daily_sync_schedule WHERE schedule_id = 1"
                ).fetchone()
                if existing is not None:
                    connection.execute(
                        """
                        UPDATE daily_sync_schedule
                        SET last_run_at = ?, last_task_id = ?, last_status = 'queued',
                            last_error = NULL, updated_at = CURRENT_TIMESTAMP
                        WHERE schedule_id = 1
                        """,
                        [reference, task["task_id"]],
                    )
                connection.execute(
                    """
                    INSERT INTO operation_audit (
                        event_id, action, actor, outcome, object_type, object_id, details_json
                    ) VALUES (?, 'daily_schedule_triggered', ?, 'success', 'operation_task', ?, ?)
                    """,
                    [
                        f"audit-{uuid4().hex}",
                        actor,
                        task["task_id"],
                        json.dumps(
                            {"trigger": "manual", "targets": normalized, "force": bool(force)},
                            ensure_ascii=False,
                        ),
                    ],
                )
                connection.execute("COMMIT")
            except Exception:
                connection.execute("ROLLBACK")
                raise
        return task, created

    def run(self, task_id: str) -> dict[str, Any]:
        task = self.tasks.get(task_id)
        if task["spec"].get("dataset") != self.dataset:
            raise ValueError("not a daily scheduled sync task")
        owner_id = f"daily-schedule-worker-{uuid4().hex}"
        if not self.tasks.start(task_id, owner_id=owner_id, message="正在启动每日定时更新"):
            return self.tasks.get(task_id)

        self._update_schedule_status(task_id, status="running", error=None)
        progress_value = 5
        progress_message = "正在启动每日定时更新"
        stop, lost = Event(), Event()

        def heartbeat() -> None:
            while not stop.wait(self.heartbeat_seconds):
                try:
                    if self.tasks.progress(
                        task_id,
                        owner_id=owner_id,
                        progress=progress_value,
                        message=progress_message,
                    ):
                        continue
                except Exception:  # noqa: BLE001
                    logger.exception("daily schedule heartbeat failed: %s", task_id)
                lost.set()
                return

        thread = Thread(target=heartbeat, daemon=True, name=f"heartbeat-{task_id}")
        thread.start()

        def report(value: int, message: str) -> None:
            nonlocal progress_value, progress_message
            progress_value, progress_message = max(1, min(int(value), 99)), message
            if not self.tasks.progress(
                task_id, owner_id=owner_id, progress=progress_value, message=progress_message
            ):
                lost.set()
                raise RuntimeError("定时更新任务租约已失效")

        spec = task["spec"]
        raw_targets = spec.get("targets") or []
        ordered_targets = [
            code for code in SCHEDULE_TARGET_EXECUTION_ORDER if code in set(raw_targets)
        ]
        slot_date_text = spec.get("slot_date") or datetime.now(SHANGHAI).date().isoformat()
        as_of = date.fromisoformat(str(slot_date_text))
        actor = str(spec.get("actor") or "scheduler")
        trigger = str(spec.get("trigger") or "schedule")
        force = bool(spec.get("force"))
        stage_results: dict[str, dict[str, Any]] = {}
        deduplicated_targets: list[str] = []

        try:
            if not ordered_targets:
                raise ValueError("未配置任何可执行的更新数据项")

            total = len(ordered_targets)
            for index, code in enumerate(ordered_targets):
                if lost.is_set():
                    raise RuntimeError("定时更新任务租约已失效")
                label = SCHEDULE_TARGET_LABELS.get(code, code)
                base_progress = 5 + int(90 * index / total)
                report(base_progress, f"正在更新（{index + 1}/{total}）：{label}")
                if not force and self.has_succeeded_dataset_today(code, as_of):
                    deduplicated_targets.append(code)
                    stage_results[code] = dict(
                        code=code,
                        label=label,
                        status="succeeded",
                        deduplicated=True,
                        duration_ms=0,
                        message="今日已完成该数据集同步（含定时/手动/systemd 独立任务），跳过重复执行；如需强制重跑请传 force=true",
                        error=None,
                    )
                    continue
                if code in ("market_vote", "market_forum") and not (
                    stage_results.get("market_heat", {}).get("status") in ("succeeded", "partial")
                    and (
                        stage_results.get("market_heat", {}).get("day")
                        or stage_results.get("market_heat", {}).get("deduplicated")
                    )
                ):
                    stage_results[code] = dict(
                        code=code,
                        label=label,
                        status="failed",
                        duration_ms=0,
                        message="跳过采集",
                        error="当日收盘快照未就绪",
                    )
                    continue
                stage_t0 = time.monotonic()
                stage_out = self._run_target(
                    code,
                    as_of=as_of,
                    actor=actor,
                    force=force,
                    report=lambda detail, pct=base_progress, lbl=label: report(
                        pct, f"{lbl}：{detail}"
                    ),
                )
                stage_out["duration_ms"] = int((time.monotonic() - stage_t0) * 1000)
                if stage_out.get("deduplicated") and code not in deduplicated_targets:
                    deduplicated_targets.append(code)
                stage_results[code] = stage_out

            # Strictly disjoint partitions: succeeded / partial / failed never overlap.
            succeeded = [
                code for code, item in stage_results.items() if item["status"] == "succeeded"
            ]
            partial = [
                code for code, item in stage_results.items() if item["status"] == "partial"
            ]
            failed = [
                code for code, item in stage_results.items() if item["status"] == "failed"
            ]
            overall_status = (
                "succeeded"
                if (not failed and not partial)
                else "partial"
                if (partial or succeeded)
                else "failed"
            )
            benchmark_timeliness = (
                self.check_benchmark_timeliness(as_of)
                if "incremental_sync" in ordered_targets
                else None
            )
            result = {
                "dataset": self.dataset,
                "status": overall_status,
                "as_of": as_of.isoformat(),
                "trigger": trigger,
                "force": force,
                "slot_key": spec.get("slot_key"),
                "targets": ordered_targets,
                "stages": stage_results,
                "succeeded_targets": succeeded,
                "partial_targets": partial,
                "failed_targets": failed,
                "deduplicated_targets": deduplicated_targets,
                "benchmark_timeliness": benchmark_timeliness,
            }
            if overall_status == "succeeded":
                message = f"每日定时更新完成（{len(succeeded)}/{total} 项成功）"
                self.tasks.succeed(
                    task_id, owner_id=owner_id, message=message, result=result
                )
                self._update_schedule_status(task_id, status="succeeded", error=None)
                self._record_completion_audit(task_id, actor, "success", result)
            else:
                issue_codes = partial + failed
                error_summary = "；".join(
                    f"{stage_results[code]['label']}：{stage_results[code].get('error') or stage_results[code]['message']}"
                    for code in issue_codes
                )[:2000]
                if overall_status == "partial":
                    if partial:
                        message = f"每日定时更新部分完成（{len(succeeded)}/{total} 项完全成功，{len(partial)} 项部分完成），已成功数据予以保留"
                    else:
                        message = f"每日定时更新部分完成（{len(succeeded)}/{total} 项成功），已成功数据予以保留"
                else:
                    message = "每日定时更新失败，请查看各项错误信息"
                self.tasks.fail(
                    task_id,
                    owner_id=owner_id,
                    message=message,
                    error=error_summary,
                    result=result,
                    progress=100,
                )
                self._update_schedule_status(
                    task_id, status=overall_status, error=error_summary
                )
                self._record_completion_audit(
                    task_id,
                    actor,
                    "warning" if overall_status == "partial" else "failure",
                    {**result, "error": error_summary},
                )
        except Exception as exc:  # noqa: BLE001
            logger.exception("daily scheduled sync task %s failed", task_id)
            error_text = str(exc)[:2000]
            self.tasks.fail(
                task_id,
                owner_id=owner_id,
                message="每日定时更新失败",
                error=error_text,
                result={"dataset": self.dataset, "stages": stage_results}
                if stage_results
                else None,
                progress=100 if stage_results else None,
            )
            self._update_schedule_status(task_id, status="failed", error=error_text)
            self._record_completion_audit(
                task_id, actor, "failure", {"error": error_text, "stages": stage_results}
            )
        finally:
            stop.set()
            thread.join(timeout=1)
        return self.tasks.get(task_id)

    def _run_target(
        self,
        code: str,
        *,
        as_of: date,
        actor: str,
        force: bool = False,
        report: Callable[[str], None],
    ) -> dict[str, Any]:
        label = SCHEDULE_TARGET_LABELS.get(code, code)
        try:
            if code == "incremental_sync":
                if self.sync_service is None:
                    raise RuntimeError("增量同步服务未配置")
                try:
                    outcome = self.sync_service.run(as_of=as_of, force=force)
                except RuntimeError as exc:
                    text = str(exc)
                    if "already running" in text:
                        return {
                            "code": code,
                            "label": label,
                            "status": "failed",
                            "message": "存在并发运维或回测任务，本次跳过",
                            "error": "当前有其他同步、备份或回测正在运行，请稍后手动重试",
                        }
                    return {
                        "code": code,
                        "label": label,
                        "status": "failed",
                        "message": "增量同步失败",
                        "error": text[:500],
                    }
                status = str(outcome.get("status") or "succeeded")
                deduplicated = bool(outcome.get("deduplicated"))
                failed_datasets = outcome.get("failed_datasets") or []
                return {
                    "code": code,
                    "label": label,
                    "status": "succeeded" if status == "succeeded" else "partial" if status == "partial" else "failed",
                    "task_id": outcome.get("task_id"),
                    "deduplicated": deduplicated,
                    "message": (
                        str(outcome.get("message") or "今日已完成增量同步，跳过重复执行")
                        if deduplicated
                        else (
                            "核心增量同步完成"
                            if status == "succeeded"
                            else f"部分数据集同步失败：{', '.join(failed_datasets)}"
                        )
                    ),
                    "error": (
                        None
                        if status == "succeeded"
                        else f"失败数据集：{', '.join(failed_datasets)}"
                    ),
                }

            if code == "market_heat":
                if self.heat_store is None:
                    raise RuntimeError("市场热度存储未配置")
                day = self.heat_store.refresh(report)
                arch = getattr(self.heat_store, "last_archive_result", None) or {}
                arch_status = arch.get("status")
                if arch_status in ("failed", "partial"):
                    err_parts = []
                    if arch.get("error"):
                        err_parts.append(str(arch["error"]))
                    elif arch.get("missing_fields"):
                        err_parts.append("缺失字段：" + "、".join(arch["missing_fields"]))
                    if arch.get("conflict_count"):
                        err_parts.append(f"跨池冲突 {arch['conflict_count']} 只")
                    err_text = "；".join(err_parts) or f"归档状态：{arch_status}"
                    return {
                        "code": code,
                        "label": label,
                        "status": "partial",
                        "message": (
                            f"{day} 收盘快照已保留，但归档失败"
                            if arch_status == "failed"
                            else f"{day} 收盘快照已保留，但归档不完整"
                        ),
                        "day": day,
                        "archive_status": arch_status,
                        "archive_version": arch.get("version"),
                        "error": err_text[:500],
                    }
                return {
                    "code": code,
                    "label": label,
                    "status": "succeeded",
                    "message": f"{day} 收盘快照已就绪",
                    "day": day,
                    "archive_status": arch_status,
                    "archive_version": arch.get("version"),
                    "error": None,
                }

            if code == "industry_snapshot":
                from ai_quant_assistant.storage.industry_refresh import IndustrySnapshotService

                cache_dir = self.heat_store.root.parent if self.heat_store is not None else None
                svc = IndustrySnapshotService(self.database, cache_dir=cache_dir)
                res = svc.refresh(as_of=as_of, source="auto")
                matched = int(res.get("matched_securities") or 0)
                return {
                    "code": code,
                    "label": label,
                    "status": "succeeded" if matched > 0 else "partial",
                    "message": (
                        f"已追加 {as_of.isoformat()} 行业快照（{matched} 只，来源 {res.get('source')}）"
                        if matched > 0
                        else f"未匹配到任何证券的 {as_of.isoformat()} 行业归属"
                    ),
                    "source": res.get("source"),
                    "source_date": res.get("source_date"),
                    "matched_securities": matched,
                    "error": None if matched > 0 else "未获取到有效行业分类",
                }

            if code in ("market_vote", "market_forum"):
                if self.heat_store is None:
                    raise RuntimeError("市场热度存储未配置")
                item = self.heat_store.collect_opinion(
                    as_of.isoformat(), code.removeprefix("market_"), report
                )
                ready = item["status"] == "ready"
                return dict(
                    code=code,
                    label=label,
                    status="succeeded" if ready else item["status"],
                    message=f"{label}已就绪" if ready else f"{label}采集不完整",
                    error=item.get("error"),
                )

            if code == "gold_price":
                if self.gold_history is None:
                    raise RuntimeError("黄金行情缓存未配置")
                self.gold_history.refresh()
                snapshot = self.gold_history.read()
                latest_day = max(snapshot["closes"]) if snapshot.get("closes") else None
                return {
                    "code": code,
                    "label": label,
                    "status": "succeeded",
                    "message": f"黄金收盘价已更新{f'（最新 {latest_day}）' if latest_day else ''}",
                    "latest_date": latest_day,
                    "error": None,
                }

            if code == "security_master":
                if self.security_master_service is None:
                    raise RuntimeError("证券主数据刷新服务未配置")
                sub_task, created = self.security_master_service.prepare(actor=actor)
                if created or sub_task["status"] == "queued":
                    sub_task = self.security_master_service.run(sub_task["task_id"])
                else:
                    deadline = time.monotonic() + 30
                    while sub_task["status"] in {"queued", "running"} and time.monotonic() < deadline:
                        Event().wait(0.25)
                        sub_task = self.tasks.get(sub_task["task_id"])
                        if sub_task["status"] == "queued":
                            sub_task = self.security_master_service.run(sub_task["task_id"])
                if sub_task["status"] == "succeeded":
                    return {
                        "code": code,
                        "label": label,
                        "status": "succeeded",
                        "task_id": sub_task["task_id"],
                        "message": sub_task.get("message") or "证券主数据更新完成",
                        "error": None,
                    }
                return {
                    "code": code,
                    "label": label,
                    "status": "failed",
                    "task_id": sub_task["task_id"],
                    "message": sub_task.get("message") or "证券主数据更新未完成",
                    "error": sub_task.get("error") or "已有证券目录任务正在执行，请稍后查看",
                }

            raise ValueError(f"未知更新数据项：{code}")
        except (FeedError, GoldSourceError, BlockingIOError) as exc:
            return {
                "code": code,
                "label": label,
                "status": "failed",
                "message": f"{label}更新失败",
                "error": str(exc)[:500],
            }
        except Exception as exc:  # noqa: BLE001
            logger.exception("scheduled target %s failed", code)
            return {
                "code": code,
                "label": label,
                "status": "failed",
                "message": f"{label}更新失败",
                "error": str(exc)[:500],
            }

    def _update_schedule_status(
        self, task_id: str, *, status: str, error: str | None
    ) -> None:
        if not self.database.path.is_file():
            return
        try:
            with self.database.connect() as connection:
                if not self._has_schedule_table(connection):
                    return
                connection.execute(
                    """
                    UPDATE daily_sync_schedule
                    SET last_status = ?, last_error = ?, last_task_id = ?,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE schedule_id = 1 AND (last_task_id = ? OR last_task_id IS NULL)
                    """,
                    [status, error, task_id, task_id],
                )
        except Exception:  # noqa: BLE001
            logger.exception("failed to update daily_sync_schedule status for %s", task_id)

    def _record_completion_audit(
        self, task_id: str, actor: str, outcome: str, details: dict[str, Any]
    ) -> None:
        if self.audit is None:
            return
        try:
            self.audit.record(
                "daily_schedule_completed",
                actor=actor,
                outcome=outcome,
                object_type="operation_task",
                object_id=task_id,
                details=details,
            )
        except Exception:  # noqa: BLE001
            logger.exception("failed to write completion audit for %s", task_id)
