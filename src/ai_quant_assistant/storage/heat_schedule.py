"""Configurable, file-backed schedule & execution engine for Phase-06 archive tasks.

Persisted separately under `cache/market-archive-v1/schedules.json` so DuckDB Schema
and existing user `daily_sync_schedule` settings remain completely untouched.
All tasks and opinion channels are disabled by default.

Concurrency guarantees (P0-5):
- Each task has its own OS-level flock (`.task-{code}.lock`) held for the entire run.
- New instances NEVER blindly mark an actively running task as `interrupted`.
- Claiming `(code, day)` is atomic under `self.lock` after acquiring the task flock.
- Stale task recovery runs ONLY when the task flock can be acquired AND the lease/PID is dead.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from ai_quant_assistant.providers.market_heat import SHANGHAI
from ai_quant_assistant.research.heat_quality import SCHEDULE_TEMPLATES
from ai_quant_assistant.storage.locks import InterProcessFileLock

logger = logging.getLogger(__name__)
TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
OPINION_CHANNELS = ("vote", "forum", "snowball")


def _pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


class HeatScheduleStore:
    """Manages Phase-06 archive schedules with cross-process locking, bounded retries & recovery."""

    def __init__(self, cache: Path):
        self.root = Path(cache) / "market-archive-v1"
        self.path = self.root / "schedules.json"
        self.lock = InterProcessFileLock(
            self.root / ".schedule.lock", description="归档调度配置更新中"
        )

    def _task_lock(self, code: str) -> InterProcessFileLock:
        return InterProcessFileLock(
            self.root / f".task-{code}.lock", description=f"归档任务 {code} 执行中"
        )

    def _default_state(self) -> dict:
        tasks = {}
        for tpl in SCHEDULE_TEMPLATES:
            item = {
                "code": tpl["code"],
                "label": tpl["label"],
                "time": tpl["time"],
                "timezone": tpl["timezone"],
                "calendar": tpl["calendar"],
                "description": tpl["description"],
                "enabled": False,
                "enabled_at": None,
                "max_retries": 2,
                "timeout_seconds": 300,
                "last_run_day": None,
                "last_run_at": None,
                "last_status": "idle",
                "last_error": None,
                "attempts_today": 0,
                "pid": None,
                "lease_until": None,
                "logs": [],
            }
            if tpl["code"] == "live_opinion":
                item["channels"] = {ch: False for ch in OPINION_CHANNELS}
            tasks[tpl["code"]] = item
        return {"version": 1, "tasks": tasks, "updated_at": None}

    def _read_raw(self) -> dict:
        if not self.path.exists():
            return self._default_state()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.exception("Corrupt heat schedule file %s; returning defaults", self.path)
            return self._default_state()
        base = self._default_state()
        stored = data.get("tasks") if isinstance(data, dict) else {}
        if isinstance(stored, dict):
            for code, item in stored.items():
                if code in base["tasks"] and isinstance(item, dict):
                    for k, v in item.items():
                        if k == "channels" and isinstance(v, dict) and code == "live_opinion":
                            base["tasks"][code]["channels"] = {
                                ch: bool(v.get(ch, False)) for ch in OPINION_CHANNELS
                            }
                        elif k in base["tasks"][code]:
                            base["tasks"][code][k] = v
        base["updated_at"] = data.get("updated_at") if isinstance(data, dict) else None
        return base

    def _write_raw(self, state: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        state["updated_at"] = datetime.now(SHANGHAI).isoformat(timespec="seconds")
        with NamedTemporaryFile(
            dir=self.root, delete=False, mode="w", encoding="utf-8", suffix=".tmp"
        ) as tmp_f:
            tmp_path = Path(tmp_f.name)
            json.dump(state, tmp_f, ensure_ascii=False, indent=2)
        try:
            tmp_path.replace(self.path)
        finally:
            tmp_path.unlink(missing_ok=True)

    def recover_stale(self, *, now_epoch: float | None = None) -> list[str]:
        """Mark abandoned `running` tasks as `interrupted` ONLY when lock is free and lease/PID dead."""
        if not self.path.exists():
            return []
        recovered: list[str] = []
        now_ts = time.time() if now_epoch is None else float(now_epoch)
        for tpl in SCHEDULE_TEMPLATES:
            code = tpl["code"]
            tlock = self._task_lock(code)
            try:
                with tlock.hold(timeout_seconds=0):
                    with self.lock.hold(timeout_seconds=5):
                        state = self._read_raw()
                        task = state["tasks"].get(code)
                        if not task or task.get("last_status") != "running":
                            continue
                        lease = task.get("lease_until")
                        pid = task.get("pid")
                        # Lock is free here, so any leftover `running` row with expired lease or dead/no PID is stale.
                        if lease is not None and now_ts < float(lease) and _pid_alive(pid):
                            continue
                        task["last_status"] = "interrupted"
                        task["last_error"] = "检测到任务执行进程已退出或租约过期，已安全标记中断"
                        task["pid"] = None
                        task["lease_until"] = None
                        task["logs"] = list(task.get("logs") or [])[-29:] + [
                            {
                                "at": datetime.now(SHANGHAI).isoformat(timespec="seconds"),
                                "status": "interrupted",
                                "message": task["last_error"],
                            }
                        ]
                        self._write_raw(state)
                        recovered.append(code)
            except RuntimeError:
                # Another live process actively holds this task's flock — NEVER interrupt it!
                continue
        return recovered

    def list_tasks(self) -> list[dict]:
        state = self._read_raw()
        order = [t["code"] for t in SCHEDULE_TEMPLATES]
        return [state["tasks"][c] for c in order]

    def update_task(
        self,
        code: str,
        *,
        enabled: bool | None = None,
        run_time: str | None = None,
        max_retries: int | None = None,
        timeout_seconds: int | None = None,
        channels: dict[str, bool] | None = None,
        now: datetime | None = None,
    ) -> dict:
        stamp = (now or datetime.now(SHANGHAI)).isoformat(timespec="seconds")
        with self.lock.hold(timeout_seconds=5):
            state = self._read_raw()
            if code not in state["tasks"]:
                raise KeyError(f"未知归档调度任务：{code}")
            task = state["tasks"][code]
            if run_time is not None:
                if not TIME_RE.fullmatch(run_time.strip()):
                    raise ValueError("时间格式必须为 HH:MM（北京时间 24 小时制）")
                task["time"] = run_time.strip()
            if max_retries is not None:
                if not (0 <= int(max_retries) <= 5):
                    raise ValueError("最大重试次数必须在 0 到 5 之间")
                task["max_retries"] = int(max_retries)
            if timeout_seconds is not None:
                if not (1 <= int(timeout_seconds) <= 1800):
                    raise ValueError("超时秒数必须在 1 到 1800 之间")
                task["timeout_seconds"] = int(timeout_seconds)
            if channels is not None and code == "live_opinion":
                cur_ch = dict(task.get("channels") or {ch: False for ch in OPINION_CHANNELS})
                for ch, val in channels.items():
                    if ch in OPINION_CHANNELS:
                        cur_ch[ch] = bool(val)
                task["channels"] = cur_ch
            if enabled is not None:
                was_enabled = bool(task.get("enabled"))
                task["enabled"] = bool(enabled)
                if task["enabled"] and not was_enabled:
                    task["enabled_at"] = stamp
                elif not task["enabled"]:
                    task["enabled_at"] = None
            self._write_raw(state)
            return dict(task)

    def record_run(
        self,
        code: str,
        *,
        day: str,
        status: str,
        message: str = "",
        error: str | None = None,
        pid: int | None = None,
        lease_until: float | None = None,
    ) -> dict:
        stamp = datetime.now(SHANGHAI).isoformat(timespec="seconds")
        with self.lock.hold(timeout_seconds=5):
            state = self._read_raw()
            if code not in state["tasks"]:
                raise KeyError(f"未知归档调度任务：{code}")
            task = state["tasks"][code]
            if task.get("last_run_day") != day:
                task["attempts_today"] = 0
            if status == "running":
                task["attempts_today"] = int(task.get("attempts_today") or 0) + 1
                task["pid"] = os.getpid() if pid is None else pid
                task["lease_until"] = lease_until
            else:
                if status in ("done", "partial", "failed") and task.get("last_status") != "running":
                    task["attempts_today"] = int(task.get("attempts_today") or 0) + 1
                task["pid"] = None
                task["lease_until"] = None
            task["last_run_day"] = day
            task["last_run_at"] = stamp
            task["last_status"] = status
            task["last_error"] = error
            logs = list(task.get("logs") or [])
            logs.append(
                {"at": stamp, "day": day, "status": status, "message": message or (error or "")}
            )
            task["logs"] = logs[-30:]
            self._write_raw(state)
            return dict(task)

    def _is_due_task(
        self, task: dict, *, today: str, hhmm: str, is_trading_day: bool | None
    ) -> bool:
        if not task.get("enabled"):
            return False
        if hhmm < task["time"]:
            return False
        if task["calendar"] == "trading_days" and is_trading_day is not True:
            return False
        if task.get("last_run_day") == today:
            status = task.get("last_status")
            if status in ("done", "running", "skipped"):
                return False
            if status == "partial" and task["code"] != "archive_retry_missing":
                return False
            attempts = int(task.get("attempts_today") or 0)
            if attempts >= int(task.get("max_retries", 2)) + 1:
                return False
        return True

    def due_tasks(
        self,
        *,
        now: datetime | None = None,
        is_trading_day: bool | None = None,
    ) -> list[dict]:
        """Return enabled tasks due right now (respecting calendar, deduplication, and retry bounds)."""
        current = now or datetime.now(SHANGHAI)
        today = current.date().isoformat()
        hhmm = current.strftime("%H:%M")
        return [
            task
            for task in self.list_tasks()
            if self._is_due_task(task, today=today, hhmm=hhmm, is_trading_day=is_trading_day)
        ]

    def _claim_task(
        self,
        code: str,
        *,
        today: str,
        hhmm: str,
        is_trading_day: bool | None,
    ) -> dict | None:
        """Atomically re-check eligibility and transition to `running` while holding `self.lock`."""
        with self.lock.hold(timeout_seconds=5):
            state = self._read_raw()
            task = state["tasks"].get(code)
            if not task or not self._is_due_task(
                task, today=today, hhmm=hhmm, is_trading_day=is_trading_day
            ):
                return None
            timeout = max(1, int(task.get("timeout_seconds") or 300))
            if task.get("last_run_day") != today:
                task["attempts_today"] = 0
            task["attempts_today"] = int(task.get("attempts_today") or 0) + 1
            task["last_run_day"] = today
            task["last_run_at"] = datetime.now(SHANGHAI).isoformat(timespec="seconds")
            task["last_status"] = "running"
            task["last_error"] = None
            task["pid"] = os.getpid()
            task["lease_until"] = time.time() + timeout + 30.0
            logs = list(task.get("logs") or [])
            logs.append(
                {
                    "at": task["last_run_at"],
                    "day": today,
                    "status": "running",
                    "message": "开始执行",
                }
            )
            task["logs"] = logs[-30:]
            self._write_raw(state)
            return dict(task)

    def tick(
        self,
        *,
        now: datetime | None = None,
        is_trading_day: bool | None = None,
        handlers: dict[str, Callable[[str], dict]] | None = None,
    ) -> list[dict]:
        """Atomically claim and execute due enabled tasks serially with OS flock & lease protection."""
        self.recover_stale()
        current = now or datetime.now(SHANGHAI)
        today = current.date().isoformat()
        hhmm = current.strftime("%H:%M")
        results = []
        handlers = handlers or {}
        for tpl in SCHEDULE_TEMPLATES:
            code = tpl["code"]
            tlock = self._task_lock(code)
            try:
                with tlock.hold(timeout_seconds=0):
                    claimed = self._claim_task(
                        code, today=today, hhmm=hhmm, is_trading_day=is_trading_day
                    )
                    if claimed is None:
                        continue
                    fn = handlers.get(code)
                    if fn is None:
                        results.append(
                            self.record_run(
                                code,
                                day=today,
                                status="skipped",
                                message="未注册执行器，已跳过",
                            )
                        )
                        continue
                    timeout = max(1, int(claimed.get("timeout_seconds") or 300))
                    pool = ThreadPoolExecutor(max_workers=1)
                    try:
                        fut = pool.submit(fn, today)
                        outcome = fut.result(timeout=timeout)
                        status = (outcome or {}).get("status", "done")
                        if status in ("verified", "ok", "complete"):
                            status = "done"
                        elif status not in ("done", "partial", "failed", "skipped"):
                            status = "done"
                        msg = (
                            (outcome or {}).get("message") or (outcome or {}).get("note") or status
                        )
                        err = (
                            (outcome or {}).get("error")
                            if status in ("failed", "partial")
                            else None
                        )
                        rec = self.record_run(
                            code, day=today, status=status, message=msg, error=err
                        )
                    except FuturesTimeoutError:
                        rec = self.record_run(
                            code,
                            day=today,
                            status="failed",
                            error=f"执行超时（超过 {timeout} 秒）",
                            message="执行超时",
                        )
                    except Exception as exc:
                        logger.exception("Heat schedule task %s failed", code)
                        rec = self.record_run(
                            code,
                            day=today,
                            status="failed",
                            error=str(exc),
                            message=f"执行失败：{exc}",
                        )
                    finally:
                        pool.shutdown(wait=False, cancel_futures=True)
                    results.append(rec)
            except RuntimeError:
                # Another process/instance already owns this task right now.
                continue
        return results


def build_schedule_handlers(store, *, live_opinion=None) -> dict[str, Callable[[str], dict]]:
    """Build real bounded task handlers for all 5 Phase-06 archive schedule templates."""

    def _run_close(day: str) -> dict:
        messages: list[str] = []
        store.refresh(lambda msg: messages.append(msg))
        arch = store.last_archive_result or {}
        status = arch.get("status") or "done"
        if status == "complete":
            status = "done"
        return {
            "status": status,
            "message": f"{day} 收盘归档状态：{status}",
            "error": arch.get("error"),
        }

    def _run_retry_missing(day: str) -> dict:
        res = store.repair_archive(day, allow_network_missing=True)
        status = "done" if res.get("status") == "complete" else res.get("status", "failed")
        return {
            "status": status,
            "message": f"{day} 缺项重试版本 {res.get('version') or '—'}",
            "error": res.get("error"),
        }

    def _run_after_hours_supplement(day: str) -> dict:
        if not store.path(day).exists() and not store.archive.latest_path(day, "close"):
            return {"status": "skipped", "message": f"{day} 无收盘快照，跳过盘后补充"}
        res = store.repair_archive(day, allow_network_missing=False)
        status = "done" if res.get("status") == "complete" else res.get("status", "partial")
        return {
            "status": status,
            "message": f"{day} 盘后本地归档核验完成（{res.get('version') or '—'}）",
            "error": res.get("error"),
        }

    def _run_live_opinion(day: str) -> dict:
        if live_opinion is None:
            return {"status": "skipped", "message": "未配置独立舆情存储，跳过"}
        # Respect per-channel enable switches persisted on the `live_opinion` schedule (P1-7).
        task = next((t for t in store.schedules.list_tasks() if t["code"] == "live_opinion"), None)
        ch_cfg = (task or {}).get("channels") or {}
        selected = [ch for ch in OPINION_CHANNELS if ch_cfg.get(ch) is True]
        if not selected:
            return {"status": "skipped", "message": "未启用任何独立舆情渠道，已跳过"}
        stages = live_opinion.collect(day, selected, lambda _m: None)
        if not stages:
            return {"status": "skipped", "message": "无待采集独立舆情"}
        vals = list(stages.values())
        if all(v == "failed" for v in vals):
            return {"status": "failed", "error": str(stages), "message": "独立舆情全部失败"}
        if any(v in ("failed", "partial") for v in vals):
            return {
                "status": "partial",
                "error": str(stages),
                "message": f"独立舆情部分完成：{stages}",
            }
        return {"status": "done", "message": f"{day} 独立舆情已完成（{','.join(selected)}）"}

    def _run_verify_backup(_day: str) -> dict:
        bkp = store.archive.backup_archive()
        if bkp["status"] == "empty":
            return {"status": "skipped", "message": bkp["note"]}
        if bkp["status"] != "verified":
            return {"status": "failed", "error": bkp["note"], "message": bkp["note"]}
        drill = store.archive.restore_from_backup(bkp["backup_id"])
        if drill["status"] != "verified":
            return {"status": "failed", "error": drill["note"], "message": drill["note"]}
        return {
            "status": "done",
            "message": f"备份 {bkp['backup_id']} 与持久化恢复校验均通过（{drill['verified_files']} 个文件）",
        }

    return {
        "archive_close": _run_close,
        "archive_retry_missing": _run_retry_missing,
        "after_hours_supplement": _run_after_hours_supplement,
        "live_opinion": _run_live_opinion,
        "archive_verify_backup": _run_verify_backup,
    }
