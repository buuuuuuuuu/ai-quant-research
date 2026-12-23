"""Configurable, file-backed schedule & execution engine for Phase-06 archive tasks.

Persisted separately under `cache/market-archive-v1/schedules.json` so DuckDB Schema
and existing user `daily_sync_schedule` settings remain completely untouched.
All tasks are disabled by default.
"""

from __future__ import annotations

import json
import logging
import re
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


class HeatScheduleStore:
    """Manages Phase-06 archive schedules with bounded retries, timeouts, and restart recovery."""

    def __init__(self, cache: Path):
        self.root = Path(cache) / "market-archive-v1"
        self.path = self.root / "schedules.json"
        self.lock = InterProcessFileLock(
            self.root / ".schedule.lock", description="归档调度配置更新中"
        )
        self._recover_interrupted()

    def _default_state(self) -> dict:
        tasks = {}
        for tpl in SCHEDULE_TEMPLATES:
            tasks[tpl["code"]] = {
                "code": tpl["code"],
                "label": tpl["label"],
                "time": tpl["time"],
                "timezone": tpl["timezone"],
                "calendar": tpl["calendar"],
                "description": tpl["description"],
                "enabled": False,  # Always disabled by default
                "max_retries": 2,
                "timeout_seconds": 300,
                "last_run_day": None,
                "last_run_at": None,
                "last_status": "idle",
                "last_error": None,
                "attempts_today": 0,
                "logs": [],
            }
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
                    base["tasks"][code].update(
                        {k: v for k, v in item.items() if k in base["tasks"][code]}
                    )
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

    def _recover_interrupted(self) -> None:
        """Mark tasks left in `running` state after a process restart as `interrupted`."""
        if not self.path.exists():
            return
        with self.lock.hold(timeout_seconds=5):
            state = self._read_raw()
            changed = False
            for task in state["tasks"].values():
                if task.get("last_status") == "running":
                    task["last_status"] = "interrupted"
                    task["last_error"] = "进程重启，任务中断，可在到期或重试窗口恢复执行"
                    task["logs"] = task.get("logs", [])[-29:] + [
                        {
                            "at": datetime.now(SHANGHAI).isoformat(timespec="seconds"),
                            "status": "interrupted",
                            "message": task["last_error"],
                        }
                    ]
                    changed = True
            if changed:
                self._write_raw(state)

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
    ) -> dict:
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
                if not (30 <= int(timeout_seconds) <= 1800):
                    raise ValueError("超时秒数必须在 30 到 1800 之间")
                task["timeout_seconds"] = int(timeout_seconds)
            if enabled is not None:
                task["enabled"] = bool(enabled)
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
    ) -> dict:
        stamp = datetime.now(SHANGHAI).isoformat(timespec="seconds")
        with self.lock.hold(timeout_seconds=5):
            state = self._read_raw()
            if code not in state["tasks"]:
                raise KeyError(f"未知归档调度任务：{code}")
            task = state["tasks"][code]
            if task.get("last_run_day") != day:
                task["attempts_today"] = 0
            if status in ("running", "done", "partial", "failed"):
                if status == "running":
                    task["attempts_today"] = int(task.get("attempts_today") or 0) + 1
                elif task.get("last_status") != "running":
                    task["attempts_today"] = int(task.get("attempts_today") or 0) + 1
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
        due = []
        for task in self.list_tasks():
            if not task["enabled"]:
                continue
            if hhmm < task["time"]:
                continue
            if task["calendar"] == "trading_days" and is_trading_day is not True:
                continue
            if task.get("last_run_day") == today:
                status = task.get("last_status")
                if status in ("done", "running"):
                    continue
                if status == "partial" and task["code"] != "archive_retry_missing":
                    continue
                attempts = int(task.get("attempts_today") or 0)
                if attempts >= int(task.get("max_retries", 2)) + 1:
                    continue
            due.append(task)
        return due

    def tick(
        self,
        *,
        now: datetime | None = None,
        is_trading_day: bool | None = None,
        handlers: dict[str, Callable[[str], dict]] | None = None,
    ) -> list[dict]:
        """Execute due enabled tasks serially with bounded timeout and state persistence."""
        current = now or datetime.now(SHANGHAI)
        today = current.date().isoformat()
        results = []
        handlers = handlers or {}
        for task in self.due_tasks(now=current, is_trading_day=is_trading_day):
            code = task["code"]
            fn = handlers.get(code)
            if fn is None:
                rec = self.record_run(
                    code,
                    day=today,
                    status="skipped",
                    message="未注册执行器，已跳过",
                )
                results.append(rec)
                continue
            self.record_run(code, day=today, status="running", message="开始执行")
            timeout = max(30, int(task.get("timeout_seconds") or 300))
            try:
                with ThreadPoolExecutor(max_workers=1) as pool:
                    fut = pool.submit(fn, today)
                    outcome = fut.result(timeout=timeout)
                status = (outcome or {}).get("status", "done")
                if status in ("verified", "ok", "complete"):
                    status = "done"
                elif status not in ("done", "partial", "failed", "skipped"):
                    status = "done"
                msg = (outcome or {}).get("message") or (outcome or {}).get("note") or status
                err = (outcome or {}).get("error") if status in ("failed", "partial") else None
                rec = self.record_run(code, day=today, status=status, message=msg, error=err)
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
                    code, day=today, status="failed", error=str(exc), message=f"执行失败：{exc}"
                )
            results.append(rec)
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
        stages = live_opinion.collect(day, ["vote", "forum", "snowball"], lambda _m: None)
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
        return {"status": "done", "message": f"{day} 独立舆情已完成"}

    def _run_verify_backup(_day: str) -> dict:
        bkp = store.archive.backup_archive()
        if bkp["status"] == "empty":
            return {"status": "skipped", "message": bkp["note"]}
        if bkp["status"] != "verified":
            return {"status": "failed", "error": bkp["note"], "message": bkp["note"]}
        drill = store.archive.restore_drill()
        if drill["status"] != "verified":
            return {"status": "failed", "error": drill["note"], "message": drill["note"]}
        return {
            "status": "done",
            "message": f"备份 {bkp['backup_id']} 与隔离恢复校验均通过（{drill['verified_files']} 个文件）",
        }

    return {
        "archive_close": _run_close,
        "archive_retry_missing": _run_retry_missing,
        "after_hours_supplement": _run_after_hours_supplement,
        "live_opinion": _run_live_opinion,
        "archive_verify_backup": _run_verify_backup,
    }
