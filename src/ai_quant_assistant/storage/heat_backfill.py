"""Resumable, lock-protected checkpoint store for batched historical daily-bar backfill."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from threading import Event, Thread
from typing import Any

from ai_quant_assistant.providers.market_heat import SHANGHAI
from ai_quant_assistant.storage.locks import InterProcessFileLock

BatchExecutor = Callable[[list[str], str, str], dict[str, Any] | int]

VALID_SKIP_REASONS = ("new_ipo_insufficient", "suspended", "no_data", "api_failure")


def _now_iso() -> str:
    return datetime.now(SHANGHAI).isoformat(timespec="seconds")


def classify_backfill_skip(
    reason: str | None,
    *,
    listing_days: int | None = None,
    target_days: int = 252,
    status: str | None = None,
) -> str:
    """Classify non-covered symbols so permanent/transient causes are not retried infinitely."""
    text = f"{status or ''} {reason or ''}".lower()
    if listing_days is not None and listing_days < target_days:
        return "new_ipo_insufficient"
    if any(k in text for k in ("new_ipo", "ipo", "次新", "上市时间不足", "上市不足")):
        return "new_ipo_insufficient"
    if any(k in text for k in ("suspend", "停牌", "halted")):
        return "suspended"
    if any(
        k in text
        for k in ("timeout", "timed out", "connection", "network", "http", "429", "502", "503", "limit", "api", "接口", "超时", "限流")
    ):
        return "api_failure"
    if any(k in text for k in ("no_data", "empty", "无数据", "未返回", "缺失")):
        return "no_data"
    return "api_failure"


class HeatBackfillStore:
    """Persist explicit confirmation & per-batch progress for historical qfq daily-bar backfill."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.state_path = self.root / "backfill_state.json"
        self.lock_path = self.root / ".backfill.lock"
        self.pause_flag_path = self.root / ".backfill.pause"
        self._bg_thread: Thread | None = None
        self._bg_stop = Event()
        self._bg_error: str | None = None

    def _default_state(self) -> dict[str, Any]:
        return dict(
            status="idle",
            confirmed=False,
            mode="incremental",
            price_basis="qfq",
            batch_size=50,
            target_days=252,
            start_date=None,
            end_date=None,
            total_symbols=0,
            pending_symbols=[],
            completed_symbols=[],
            skipped_symbols={},
            failed_symbols={},
            exhausted_symbols={},
            symbol_retry_counts={},
            failed_classifications={},
            failed_partitions={},
            uncovered_security_count=None,
            batches=[],
            current_batch=None,
            last_run_at=None,
            paused_at=None,
            pause_seconds=0.25,
            max_retries=2,
            max_symbol_retries=3,
            updated_at=None,
        )

    def _read_unlocked(self) -> dict[str, Any]:
        if not self.state_path.exists():
            return self._default_state()
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                base = self._default_state()
                base.update(data)
                return base
        except (OSError, ValueError):
            pass
        return self._default_state()

    def _write_unlocked(self, state: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        state["updated_at"] = _now_iso()
        tmp = self.state_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.state_path)

    def _is_lock_busy(self) -> bool:
        if not self.lock_path.exists():
            return False
        lock = InterProcessFileLock(self.lock_path, description="check")
        try:
            with lock.hold(timeout_seconds=0):
                return False
        except RuntimeError:
            return True

    def is_background_running(self) -> bool:
        return self._bg_thread is not None and self._bg_thread.is_alive()

    def recover_interrupted(self) -> dict[str, Any]:
        """Recover a stale `running` state left behind after a process crash/restart."""
        state = self._read_unlocked()
        if state.get("status") != "running":
            return self._public_view(state)
        if self._is_lock_busy():
            return self._public_view(state)
        self.root.mkdir(parents=True, exist_ok=True)
        lock = InterProcessFileLock(self.lock_path, description="recover")
        try:
            with lock.hold(timeout_seconds=0):
                state = self._read_unlocked()
                if state.get("status") == "running":
                    has_work = bool(state.get("pending_symbols") or state.get("failed_symbols"))
                    has_unresolved = bool(has_work or state.get("exhausted_symbols"))
                    if has_work:
                        state["status"] = "paused"
                    elif has_unresolved:
                        state["status"] = "partial"
                    else:
                        state["status"] = "complete"
                    state["paused_at"] = _now_iso()
                    state["current_batch"] = None
                    self._write_unlocked(state)
                return self._public_view(state)
        except RuntimeError:
            return self._public_view(state)

    def read(self) -> dict[str, Any]:
        state = self._read_unlocked()
        if state.get("status") == "running" and not self._is_lock_busy():
            try:
                return self.recover_interrupted()
            except Exception:
                pass
        return self._public_view(state)

    def background_status(self) -> dict[str, Any]:
        alive = self.is_background_running()
        return {
            "background_running": alive,
            "pause_requested": self.pause_flag_path.exists() or self._bg_stop.is_set(),
            "background_error": self._bg_error,
            "state": self.read(),
        }

    @staticmethod
    def _public_view(state: dict[str, Any]) -> dict[str, Any]:
        total = int(state.get("total_symbols") or 0)
        done = len(state.get("completed_symbols") or [])
        pending = len(state.get("pending_symbols") or [])
        skipped_map = dict(state.get("skipped_symbols") or {})
        failed_map = dict(state.get("failed_symbols") or {})
        exhausted_map = dict(state.get("exhausted_symbols") or {})
        retry_counts = {
            str(k): int(v) for k, v in (state.get("symbol_retry_counts") or {}).items()
        }
        failed_cls_map = {
            str(k): str(v) for k, v in (state.get("failed_classifications") or {}).items()
        }
        failed = len(failed_map)
        failed_parts = dict(state.get("failed_partitions") or {})
        batch_size = max(1, int(state.get("batch_size") or 50))
        skip_counts: dict[str, int] = {}
        for info in skipped_map.values():
            cls = info.get("classification") if isinstance(info, dict) else str(info)
            cls = cls if cls in VALID_SKIP_REASONS else "no_data"
            skip_counts[cls] = skip_counts.get(cls, 0) + 1
        failed_details = [
            {
                "symbol": sym,
                "error": str(err),
                "classification": (
                    failed_cls_map[sym]
                    if failed_cls_map.get(sym) in VALID_SKIP_REASONS
                    else classify_backfill_skip(str(err))
                ),
                "retryable": (
                    failed_cls_map[sym]
                    if failed_cls_map.get(sym) in VALID_SKIP_REASONS
                    else classify_backfill_skip(str(err))
                )
                == "api_failure",
                "exhausted": False,
                "attempts": retry_counts.get(sym, 0),
            }
            for sym, err in sorted(failed_map.items())
        ] + [
            {
                "symbol": sym,
                "error": str(info.get("error") if isinstance(info, dict) else info),
                "classification": str(
                    (info.get("classification") if isinstance(info, dict) else None) or "api_failure"
                ),
                "retryable": False,
                "exhausted": True,
                "attempts": int(
                    (info.get("attempts") if isinstance(info, dict) else None)
                    or retry_counts.get(sym, 0)
                ),
            }
            for sym, info in sorted(exhausted_map.items())
        ]
        batches = list(state.get("batches") or [])
        last_batch = batches[-1] if batches else None
        last_run_at = state.get("last_run_at") or (last_batch.get("finished_at") if last_batch else None)
        queue_done = pending == 0 and failed == 0 and len(failed_parts) == 0
        raw_uncov = state.get("uncovered_security_count")
        uncov_cnt = max(0, int(raw_uncov)) if raw_uncov is not None else None
        all_covered = (
            queue_done
            and len(exhausted_map) == 0
            and len(skipped_map) == 0
            and (uncov_cnt is None or uncov_cnt == 0)
        )
        raw_status = str(state.get("status", "idle"))
        pub_status = "partial" if (raw_status == "complete" and not all_covered) else raw_status
        return dict(
            status=pub_status,
            queue_done=queue_done,
            all_covered=all_covered,
            uncovered_security_count=uncov_cnt,
            confirmed=bool(state.get("confirmed")),
            mode=str(state.get("mode") or "incremental"),
            price_basis=state.get("price_basis", "qfq"),
            batch_size=batch_size,
            target_days=int(state.get("target_days") or 252),
            start_date=state.get("start_date"),
            end_date=state.get("end_date"),
            total_symbols=total,
            completed_count=done,
            pending_count=pending,
            skipped_count=len(skipped_map),
            skipped_reason_counts=skip_counts,
            skipped_symbols=sorted(skipped_map.keys()),
            failed_count=failed,
            failed_symbols=sorted(failed_map.keys()),
            exhausted_count=len(exhausted_map),
            exhausted_symbols=sorted(exhausted_map.keys()),
            symbol_retry_counts=retry_counts,
            max_symbol_retries=max(1, int(state.get("max_symbol_retries") or 3)),
            failed_details=failed_details[:200],
            failed_partition_count=len(failed_parts),
            failed_partitions=failed_parts,
            remaining_batches=(pending + batch_size - 1) // batch_size if pending > 0 else 0,
            retry_batches=(failed + batch_size - 1) // batch_size if failed > 0 else 0,
            completed_batches=len(batches),
            current_batch=state.get("current_batch"),
            last_batch=last_batch,
            last_run_at=last_run_at,
            paused_at=state.get("paused_at"),
            pause_seconds=float(state.get("pause_seconds") if state.get("pause_seconds") is not None else 0.25),
            max_retries=int(state.get("max_retries") if state.get("max_retries") is not None else 2),
            updated_at=state.get("updated_at"),
        )

    def confirm_plan(
        self,
        *,
        symbols: list[str],
        start_date: str,
        end_date: str,
        batch_size: int = 50,
        target_days: int = 252,
        mode: str = "incremental",
        max_symbol_retries: int = 3,
    ) -> dict[str, Any]:
        """Save an explicit, confirmed backfill checkpoint without initiating network calls."""
        if self.is_background_running():
            raise RuntimeError("后台历史补齐任务正在运行中，请先暂停后再覆盖补齐计划")
        if not (10 <= batch_size <= 200):
            raise ValueError("每批数量必须在 10 到 200 之间")
        if mode not in ("incremental", "resync"):
            raise ValueError("同步模式仅支持 incremental（增量补齐）或 resync（重新同步）")
        if not (1 <= max_symbol_retries <= 10):
            raise ValueError("单只股票最大重试次数必须在 1 到 10 之间")
        deduped = list(dict.fromkeys(str(s).strip() for s in symbols if str(s).strip()))
        if not deduped:
            raise ValueError("待补齐证券范围为空，未覆盖已有补齐计划")
        self.root.mkdir(parents=True, exist_ok=True)
        if self.pause_flag_path.exists():
            try:
                self.pause_flag_path.unlink()
            except OSError:
                pass
        lock = InterProcessFileLock(self.lock_path, description="历史日线补齐计划锁忙")
        with lock.hold(timeout_seconds=0):
            state = dict(
                status="planned",
                confirmed=True,
                mode=mode,
                price_basis="qfq",
                batch_size=batch_size,
                target_days=target_days,
                start_date=start_date,
                end_date=end_date,
                total_symbols=len(deduped),
                pending_symbols=deduped,
                completed_symbols=[],
                skipped_symbols={},
                failed_symbols={},
                exhausted_symbols={},
                symbol_retry_counts={},
                failed_classifications={},
                failed_partitions={},
                uncovered_security_count=None,
                batches=[],
                current_batch=None,
                last_run_at=None,
                paused_at=None,
                pause_seconds=0.25,
                max_retries=2,
                max_symbol_retries=int(max_symbol_retries),
                updated_at=_now_iso(),
            )
            self._write_unlocked(state)
            return self._public_view(state)

    def pause(self) -> dict[str, Any]:
        """Request graceful pause; marks state immediately when idle or signals active worker."""
        self.root.mkdir(parents=True, exist_ok=True)
        self._bg_stop.set()
        try:
            self.pause_flag_path.write_text(_now_iso(), encoding="utf-8")
        except OSError:
            pass
        lock = InterProcessFileLock(self.lock_path, description="pause")
        try:
            with lock.hold(timeout_seconds=0):
                state = self._read_unlocked()
                if state.get("status") not in ("idle", "complete"):
                    state["status"] = "paused"
                    state["paused_at"] = _now_iso()
                    state["current_batch"] = None
                    self._write_unlocked(state)
                return self._public_view(state)
        except RuntimeError:
            # Active batch will stop cleanly right after current chunk completes.
            return self.read()

    def start_background(
        self,
        *,
        executor: BatchExecutor,
        retry_only: bool = False,
        operation_lock=None,
        disk_check: Callable[[], dict[str, Any]] | None = None,
        coverage_check: Callable[[], dict[str, Any]] | None = None,
        pause_seconds: float = 0.25,
        max_retries: int = 2,
        max_symbol_retries: int | None = None,
        backoff_base_seconds: float = 0.5,
    ) -> dict[str, Any]:
        """Launch a bounded background backfill loop on a daemon thread."""
        if self.is_background_running():
            raise RuntimeError("后台历史补齐任务已在运行中")
        state = self._read_unlocked()
        if not state.get("confirmed"):
            raise ValueError("补齐计划尚未确认，请先确认计划")
        self._bg_stop.clear()
        self._bg_error = None
        if self.pause_flag_path.exists():
            try:
                self.pause_flag_path.unlink()
            except OSError:
                pass

        def _worker() -> None:
            try:
                while not self._bg_stop.is_set() and not self.pause_flag_path.exists():
                    prev_done = self._read_unlocked()
                    if retry_only and not (prev_done.get("failed_symbols") or {}):
                        break
                    if (
                        not retry_only
                        and not (prev_done.get("pending_symbols") or [])
                        and not (prev_done.get("failed_symbols") or {})
                    ):
                        break
                    cur = self.run_next_batch(
                        executor=executor,
                        max_batches=1,
                        retry_only=retry_only,
                        operation_lock=operation_lock,
                        disk_check=disk_check,
                        coverage_check=coverage_check,
                        pause_seconds=pause_seconds,
                        max_retries=max_retries,
                        max_symbol_retries=max_symbol_retries,
                        backoff_base_seconds=backoff_base_seconds,
                        stop_event=self._bg_stop,
                    )
                    if cur.get("status") in ("complete", "paused", "failed"):
                        break
                    if retry_only and cur.get("failed_count", 0) == 0:
                        break
                    if (
                        not retry_only
                        and cur.get("pending_count", 0) == 0
                        and cur.get("failed_count", 0) == 0
                    ):
                        break
                    if pause_seconds > 0 and self._bg_stop.wait(pause_seconds):
                        break
            except Exception as exc:  # noqa: BLE001
                self._bg_error = str(exc)

        self._bg_thread = Thread(target=_worker, daemon=True, name="heat-backfill-bg")
        self._bg_thread.start()
        return self.background_status()

    def run_next_batch(
        self,
        *,
        executor: BatchExecutor,
        max_batches: int = 1,
        retry_only: bool = False,
        operation_lock=None,
        disk_check: Callable[[], dict[str, Any]] | None = None,
        coverage_check: Callable[[], dict[str, Any]] | None = None,
        pause_seconds: float = 0.0,
        max_retries: int = 0,
        max_symbol_retries: int | None = None,
        backoff_base_seconds: float = 0.25,
        stop_event: Event | None = None,
    ) -> dict[str, Any]:
        """Execute up to `max_batches` bounded incremental batches, persisting after each.

        Queue separation & bounded retry guarantees:
        - Normal execution (`retry_only=False`) ALWAYS prioritizes unattempted `pending_symbols`.
        - Non-retryable symbols (`new_ipo_insufficient`, `suspended`, `no_data`) move into
          `skipped_symbols` and NEVER re-enter automatic execution.
        - Retryable failures increment persistent `symbol_retry_counts[sym]`. Once a symbol
          reaches `max_symbol_retries`, it moves into `exhausted_symbols` and stops auto-retrying.
        - `status` is NEVER `complete` while any symbol remains failed or exhausted.
        """
        if max_batches < 1 or max_batches > 10:
            raise ValueError("单次执行批次数必须在 1 到 10 之间")
        self.root.mkdir(parents=True, exist_ok=True)
        if disk_check is not None:
            budget = disk_check()
            if not budget.get("ok", True):
                raise RuntimeError(str(budget.get("reason") or "磁盘可用空间不足，已阻止补齐"))

        def _execute_locked() -> dict[str, Any]:
            if self.pause_flag_path.exists():
                try:
                    self.pause_flag_path.unlink()
                except OSError:
                    pass
            state = self._read_unlocked()
            if not state.get("confirmed"):
                raise ValueError("补齐计划尚未确认，请先确认计划")
            pending: list[str] = list(state.get("pending_symbols") or [])
            completed: list[str] = list(state.get("completed_symbols") or [])
            completed_set = set(completed)
            skipped: dict[str, dict[str, Any]] = dict(state.get("skipped_symbols") or {})
            failed: dict[str, str] = dict(state.get("failed_symbols") or {})
            exhausted: dict[str, dict[str, Any]] = dict(state.get("exhausted_symbols") or {})
            retry_counts: dict[str, int] = {
                str(k): int(v) for k, v in (state.get("symbol_retry_counts") or {}).items()
            }
            failed_cls: dict[str, str] = {
                str(k): str(v) for k, v in (state.get("failed_classifications") or {}).items()
            }
            failed_parts: dict[str, dict[str, Any]] = dict(state.get("failed_partitions") or {})
            batches: list[dict[str, Any]] = list(state.get("batches") or [])
            sym_retry_limit = max(
                1,
                int(
                    max_symbol_retries
                    if max_symbol_retries is not None
                    else (state.get("max_symbol_retries") or 3)
                ),
            )
            state["max_symbol_retries"] = sym_retry_limit

            # Drop any non-retryable or exhausted entries mistakenly sitting in pending/failed.
            pending = [s for s in pending if s not in skipped and s not in exhausted]
            for s in list(failed.keys()):
                if s in skipped or s in exhausted:
                    failed.pop(s, None)
                    failed_cls.pop(s, None)

            if not pending and not failed and not failed_parts:
                state["pending_symbols"] = pending
                state["failed_symbols"] = failed
                uncov = state.get("uncovered_security_count")
                if coverage_check is not None:
                    try:
                        cov_res = coverage_check() or {}
                        if cov_res.get("uncovered_security_count") is not None:
                            uncov = max(0, int(cov_res["uncovered_security_count"]))
                            state["uncovered_security_count"] = uncov
                    except Exception:  # noqa: BLE001
                        pass
                has_uncov = uncov is not None and int(uncov) > 0
                state["status"] = "partial" if (exhausted or skipped or has_uncov) else "complete"
                state["current_batch"] = None
                self._write_unlocked(state)
                return self._public_view(state)

            batch_size = max(1, int(state.get("batch_size") or 50))
            start_date = str(state.get("start_date") or "")
            end_date = str(state.get("end_date") or "")
            state["pause_seconds"] = float(pause_seconds)
            state["max_retries"] = int(max(0, max_retries))

            for batch_idx in range(max_batches):
                if (stop_event is not None and stop_event.is_set()) or self.pause_flag_path.exists():
                    state["status"] = "paused"
                    state["paused_at"] = _now_iso()
                    state["current_batch"] = None
                    self._write_unlocked(state)
                    return self._public_view(state)

                if retry_only:
                    if not failed:
                        break
                    chunk = list(failed.keys())[:batch_size]
                    chunk_set = set(chunk)
                    rest = [s for s in pending if s not in chunk_set]
                else:
                    if not pending and not failed:
                        break
                    if pending:
                        chunk = pending[:batch_size]
                        rest = pending[batch_size:]
                    else:
                        chunk = list(failed.keys())[:batch_size]
                        rest = []
                    chunk_set = set(chunk)

                batch_no = len(batches) + 1
                started_at = _now_iso()
                state["status"] = "running"
                state["paused_at"] = None
                state["current_batch"] = batch_no
                state["last_run_at"] = started_at
                self._write_unlocked(state)

                attempts = 1 + max(0, int(max_retries))
                last_exc: Exception | None = None
                outcome: dict[str, Any] | int | None = None
                for attempt in range(attempts):
                    try:
                        outcome = executor(chunk, start_date, end_date)
                        last_exc = None
                        break
                    except Exception as exc:  # noqa: BLE001
                        last_exc = exc
                        if attempt + 1 < attempts:
                            delay = min(10.0, backoff_base_seconds * (2**attempt))
                            if delay > 0:
                                time.sleep(delay)

                try:
                    if last_exc is not None:
                        raise last_exc
                    batch_failed_cls: dict[str, str] = {}
                    if isinstance(outcome, int):
                        rows_written = outcome
                        batch_failed: dict[str, str] = {}
                        batch_skipped: dict[str, dict[str, Any]] = {}
                        batch_failed_parts: dict[str, dict[str, Any]] = {}
                    else:
                        rows_written = int((outcome or {}).get("rows_written") or 0)
                        raw_skip = (outcome or {}).get("skipped") or {}
                        batch_skipped = {}
                        batch_failed = {}
                        for sk_sym, sk_val in raw_skip.items():
                            sk_str = str(sk_sym)
                            if isinstance(sk_val, dict):
                                raw_cls = str(sk_val.get("classification") or "").strip()
                                if raw_cls in VALID_SKIP_REASONS:
                                    cls = raw_cls
                                else:
                                    cls = classify_backfill_skip(
                                        sk_val.get("reason") or raw_cls,
                                        listing_days=sk_val.get("listing_days"),
                                        target_days=int(state.get("target_days") or 252),
                                    )
                                reason_text = str(sk_val.get("reason") or cls)
                            else:
                                cls = classify_backfill_skip(
                                    str(sk_val),
                                    target_days=int(state.get("target_days") or 252),
                                )
                                reason_text = str(sk_val)
                            if cls == "api_failure":
                                batch_failed.setdefault(sk_str, reason_text)
                                batch_failed_cls.setdefault(sk_str, "api_failure")
                            else:
                                batch_skipped[sk_str] = {
                                    "classification": cls,
                                    "reason": reason_text,
                                    "recorded_at": _now_iso(),
                                }
                        for k, v in ((outcome or {}).get("failed") or {}).items():
                            k_str = str(k)
                            if isinstance(v, dict):
                                v_str = str(v.get("error") or v.get("reason") or v.get("classification") or "")
                                raw_cls = str(v.get("classification") or "").strip()
                                cls = (
                                    raw_cls
                                    if raw_cls in VALID_SKIP_REASONS
                                    else classify_backfill_skip(
                                        v_str,
                                        listing_days=v.get("listing_days"),
                                        target_days=int(state.get("target_days") or 252),
                                    )
                                )
                            else:
                                v_str = str(v)
                                cls = classify_backfill_skip(
                                    v_str, target_days=int(state.get("target_days") or 252)
                                )
                            if cls != "api_failure":
                                # Non-retryable classification MUST NOT enter retry queue.
                                batch_skipped.setdefault(
                                    k_str,
                                    {
                                        "classification": cls,
                                        "reason": v_str,
                                        "recorded_at": _now_iso(),
                                    },
                                )
                            else:
                                batch_failed[k_str] = v_str
                                batch_failed_cls[k_str] = cls
                        raw_fp = (outcome or {}).get("failed_partitions") or {}
                        batch_failed_parts = {
                            str(pk): (
                                dict(info) if isinstance(info, dict) else {"error": str(info)}
                            )
                            for pk, info in raw_fp.items()
                        }
                        for pk, info in batch_failed_parts.items():
                            psym = str(info.get("symbol") or "").strip()
                            if psym and psym not in batch_failed and psym not in batch_skipped:
                                err_txt = str(info.get("error") or f"partition failed: {pk}")
                                raw_cls = str(info.get("classification") or "").strip()
                                cls = (
                                    raw_cls
                                    if raw_cls in VALID_SKIP_REASONS
                                    else classify_backfill_skip(
                                        err_txt, target_days=int(state.get("target_days") or 252)
                                    )
                                )
                                if cls != "api_failure":
                                    batch_skipped[psym] = {
                                        "classification": cls,
                                        "reason": err_txt,
                                        "recorded_at": _now_iso(),
                                    }
                                else:
                                    batch_failed[psym] = err_txt
                                    batch_failed_cls[psym] = cls

                    succeeded = [
                        s for s in chunk if s not in batch_failed and s not in batch_skipped
                    ]
                    for sym in succeeded:
                        failed.pop(sym, None)
                        failed_cls.pop(sym, None)
                        retry_counts.pop(sym, None)
                        exhausted.pop(sym, None)
                        skipped.pop(sym, None)
                        for pk in [
                            k for k, v in failed_parts.items() if str(v.get("symbol") or "") == sym
                        ]:
                            failed_parts.pop(pk, None)
                        if sym not in completed_set:
                            completed.append(sym)
                            completed_set.add(sym)
                    for sym, sk_info in batch_skipped.items():
                        failed.pop(sym, None)
                        failed_cls.pop(sym, None)
                        exhausted.pop(sym, None)
                        for pk in [
                            k for k, v in failed_parts.items() if str(v.get("symbol") or "") == sym
                        ]:
                            failed_parts.pop(pk, None)
                        skipped[sym] = sk_info
                        if sym in completed_set:
                            completed = [s for s in completed if s != sym]
                            completed_set.discard(sym)
                    for sym, err in batch_failed.items():
                        skipped.pop(sym, None)
                        for pk in [
                            k for k, v in failed_parts.items() if str(v.get("symbol") or "") == sym
                        ]:
                            failed_parts.pop(pk, None)
                        count = retry_counts.get(sym, 0) + 1
                        retry_counts[sym] = count
                        sym_cls = batch_failed_cls.get(sym, "api_failure")
                        if count >= sym_retry_limit:
                            failed.pop(sym, None)
                            failed_cls.pop(sym, None)
                            exhausted[sym] = {
                                "classification": sym_cls,
                                "error": f"{err}（已达重试上限 {count}/{sym_retry_limit}）",
                                "attempts": count,
                                "exhausted_at": _now_iso(),
                            }
                        else:
                            failed[sym] = err
                            failed_cls[sym] = sym_cls
                    for pk, info in batch_failed_parts.items():
                        psym = str(info.get("symbol") or "").strip()
                        if psym not in skipped:
                            failed_parts[pk] = info
                    if batch_failed:
                        failed_set = set(batch_failed.keys())
                        completed = [s for s in completed if s not in failed_set]
                        completed_set = set(completed)

                    # Keep failed/exhausted/skipped strictly out of pending_symbols.
                    pending = [
                        s
                        for s in rest
                        if s not in batch_failed
                        and s not in batch_skipped
                        and s not in exhausted
                        and s not in skipped
                        and s not in chunk_set
                    ]

                    b_status = "partial" if batch_failed else "ok"
                    finished_at = _now_iso()
                    batches.append(
                        dict(
                            batch_no=batch_no,
                            retry_only=retry_only,
                            symbols_count=len(chunk),
                            succeeded_count=len(succeeded),
                            skipped_count=len(batch_skipped),
                            failed_count=len(batch_failed),
                            failed_partition_count=len(batch_failed_parts),
                            rows_written=rows_written,
                            status=b_status,
                            started_at=started_at,
                            finished_at=finished_at,
                            error="; ".join(f"{k}:{v}" for k, v in list(batch_failed.items())[:5])
                            or None,
                        )
                    )
                except Exception as exc:
                    for sym in chunk:
                        count = retry_counts.get(sym, 0) + 1
                        retry_counts[sym] = count
                        if count >= sym_retry_limit:
                            failed.pop(sym, None)
                            exhausted[sym] = {
                                "classification": "api_failure",
                                "error": f"{exc}（已达重试上限 {count}/{sym_retry_limit}）",
                                "attempts": count,
                                "exhausted_at": _now_iso(),
                            }
                        else:
                            failed[sym] = str(exc)
                        failed_parts[f"{sym}:batch"] = {
                            "symbol": sym,
                            "status": "batch_failed",
                            "error": str(exc),
                        }
                    failed_set = set(chunk)
                    completed = [s for s in completed if s not in failed_set]
                    pending = [s for s in rest if s not in failed_set and s not in exhausted and s not in skipped]
                    finished_at = _now_iso()
                    batches.append(
                        dict(
                            batch_no=batch_no,
                            retry_only=retry_only,
                            symbols_count=len(chunk),
                            succeeded_count=0,
                            skipped_count=0,
                            failed_count=len(chunk),
                            failed_partition_count=len(chunk),
                            rows_written=0,
                            status="failed",
                            started_at=started_at,
                            finished_at=finished_at,
                            error=str(exc),
                        )
                    )
                    state["pending_symbols"] = pending
                    state["completed_symbols"] = completed
                    state["skipped_symbols"] = skipped
                    state["failed_symbols"] = failed
                    state["failed_classifications"] = failed_cls
                    state["exhausted_symbols"] = exhausted
                    state["symbol_retry_counts"] = retry_counts
                    state["failed_partitions"] = failed_parts
                    state["batches"] = batches
                    state["current_batch"] = None
                    state["last_run_at"] = finished_at
                    state["status"] = "partial" if (completed or skipped) else "failed"
                    self._write_unlocked(state)
                    return self._public_view(state)

                state["pending_symbols"] = pending
                state["completed_symbols"] = completed
                state["skipped_symbols"] = skipped
                state["failed_symbols"] = failed
                state["failed_classifications"] = failed_cls
                state["exhausted_symbols"] = exhausted
                state["symbol_retry_counts"] = retry_counts
                state["failed_partitions"] = failed_parts
                state["batches"] = batches
                state["last_run_at"] = finished_at
                state["current_batch"] = None
                if (stop_event is not None and stop_event.is_set()) or self.pause_flag_path.exists():
                    state["status"] = "paused"
                    state["paused_at"] = finished_at
                else:
                    uncov = state.get("uncovered_security_count")
                    if coverage_check is not None:
                        try:
                            cov_res = coverage_check() or {}
                            if cov_res.get("uncovered_security_count") is not None:
                                uncov = max(0, int(cov_res["uncovered_security_count"]))
                                state["uncovered_security_count"] = uncov
                            cov_syms = {
                                str(s).strip()
                                for s in (cov_res.get("covered_symbols") or ())
                                if str(s).strip()
                            }
                            if cov_syms and str(state.get("mode") or "incremental") == "incremental":
                                reconciled_now: set[str] = set()
                                pending = [
                                    s for s in pending if not (s in cov_syms and not reconciled_now.add(s))
                                ]
                                for s in list(failed.keys()):
                                    if s in cov_syms:
                                        reconciled_now.add(s)
                                        failed.pop(s, None)
                                for s in list(exhausted.keys()):
                                    if s in cov_syms:
                                        reconciled_now.add(s)
                                        exhausted.pop(s, None)
                                for s in list(skipped.keys()):
                                    if s in cov_syms:
                                        reconciled_now.add(s)
                                        skipped.pop(s, None)
                                for pk in [
                                    k
                                    for k, v in failed_parts.items()
                                    if str(v.get("symbol") or "").strip() in cov_syms
                                ]:
                                    failed_parts.pop(pk, None)
                                for s in sorted(reconciled_now):
                                    retry_counts.pop(s, None)
                                    failed_cls.pop(s, None)
                                    if s not in completed_set:
                                        completed.append(s)
                                        completed_set.add(s)
                                state["pending_symbols"] = pending
                                state["completed_symbols"] = completed
                                state["failed_symbols"] = failed
                                state["exhausted_symbols"] = exhausted
                                state["skipped_symbols"] = skipped
                                state["symbol_retry_counts"] = retry_counts
                                state["failed_classifications"] = failed_cls
                                state["failed_partitions"] = failed_parts
                        except Exception:  # noqa: BLE001
                            pass
                    has_uncov = uncov is not None and int(uncov) > 0
                    if failed or failed_parts or exhausted or skipped or pending or has_uncov:
                        state["status"] = (
                            "partial" if (completed or skipped or not failed) else "failed"
                        )
                    else:
                        state["status"] = "complete"
                self._write_unlocked(state)

                if state["status"] == "paused":
                    break
                if batch_idx + 1 < max_batches and pause_seconds > 0:
                    time.sleep(pause_seconds)

            return self._public_view(state)

        lock = InterProcessFileLock(
            self.lock_path, description="历史日线补齐任务正在运行，请勿并发触发"
        )
        with lock.hold(timeout_seconds=0):
            if operation_lock is not None:
                with operation_lock.hold():
                    return _execute_locked()
            return _execute_locked()

    def reconcile_covered(
        self,
        covered_symbols: set[str],
        *,
        uncovered_count: int | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        target_days: int | None = None,
        mode: str | None = None,
    ) -> tuple[dict[str, Any], int]:
        """Reconcile an incremental checkpoint against fresh DB coverage before/after execution.

        Moves symbols already covered in the target window out of `pending_symbols`,
        `failed_symbols`, `exhausted_symbols`, and `skipped_symbols` (along with their
        `failed_partitions`, `failed_classifications`, and `symbol_retry_counts`) into
        `completed_symbols`. Refuses to mutate a checkpoint whose `start_date`, `end_date`,
        `target_days`, or `mode` does not match the caller's window. Leaves `resync` plans
        untouched. Returns `(public_state, reconciled_count)`.
        """
        self.root.mkdir(parents=True, exist_ok=True)
        lock = InterProcessFileLock(
            self.lock_path, description="历史日线补齐任务正在运行，请勿并发触发"
        )
        with lock.hold(timeout_seconds=0):
            state = self._read_unlocked()
            saved_mode = str(state.get("mode") or "incremental")
            if not state.get("confirmed") or saved_mode != "incremental":
                return self._public_view(state), 0
            if mode is not None and str(mode) != saved_mode:
                return self._public_view(state), 0
            if start_date is not None and str(state.get("start_date") or "") != str(start_date):
                return self._public_view(state), 0
            if end_date is not None and str(state.get("end_date") or "") != str(end_date):
                return self._public_view(state), 0
            if target_days is not None and int(state.get("target_days") or 252) != int(target_days):
                return self._public_view(state), 0
            covered = {str(s).strip() for s in covered_symbols if str(s).strip()}
            pending = list(state.get("pending_symbols") or [])
            completed = list(state.get("completed_symbols") or [])
            completed_set = set(completed)
            failed = dict(state.get("failed_symbols") or {})
            exhausted = dict(state.get("exhausted_symbols") or {})
            skipped_map = dict(state.get("skipped_symbols") or {})
            retry_counts = {
                str(k): int(v) for k, v in (state.get("symbol_retry_counts") or {}).items()
            }
            failed_cls = dict(state.get("failed_classifications") or {})
            failed_parts = dict(state.get("failed_partitions") or {})

            reconciled: set[str] = set()
            new_pending: list[str] = []
            for sym in pending:
                if sym in covered:
                    reconciled.add(sym)
                else:
                    new_pending.append(sym)
            for sym in list(failed.keys()):
                if sym in covered:
                    reconciled.add(sym)
                    failed.pop(sym, None)
            for sym in list(exhausted.keys()):
                if sym in covered:
                    reconciled.add(sym)
                    exhausted.pop(sym, None)
            for sym in list(skipped_map.keys()):
                if sym in covered:
                    reconciled.add(sym)
                    skipped_map.pop(sym, None)

            removed_parts = 0
            for pk in [
                k for k, v in failed_parts.items() if str(v.get("symbol") or "").strip() in covered
            ]:
                failed_parts.pop(pk, None)
                removed_parts += 1

            # Also clear lingering retry counts/classifications for any covered symbol
            # reconciled from pending, failed, exhausted, or skipped.
            retry_cleared = False
            for sym in sorted(reconciled):
                if sym in retry_counts:
                    retry_counts.pop(sym, None)
                    retry_cleared = True
                if sym in failed_cls:
                    failed_cls.pop(sym, None)
                if sym not in completed_set:
                    completed.append(sym)
                    completed_set.add(sym)

            prev_uncov = state.get("uncovered_security_count")
            new_uncov = max(0, int(uncovered_count)) if uncovered_count is not None else prev_uncov
            uncov_changed = new_uncov != prev_uncov
            has_uncov = new_uncov is not None and int(new_uncov) > 0

            target_status = (
                "complete"
                if (
                    not new_pending
                    and not failed
                    and not failed_parts
                    and not exhausted
                    and not skipped_map
                    and not has_uncov
                )
                else "partial"
                if (completed or reconciled or skipped_map or exhausted or has_uncov)
                else state.get("status", "planned")
            )
            if (
                not reconciled
                and not removed_parts
                and not retry_cleared
                and not uncov_changed
                and target_status == state.get("status")
            ):
                return self._public_view(state), 0

            state["pending_symbols"] = new_pending
            state["completed_symbols"] = completed
            state["failed_symbols"] = failed
            state["exhausted_symbols"] = exhausted
            state["skipped_symbols"] = skipped_map
            state["symbol_retry_counts"] = retry_counts
            state["failed_classifications"] = failed_cls
            state["failed_partitions"] = failed_parts
            state["uncovered_security_count"] = new_uncov
            state["status"] = target_status
            self._write_unlocked(state)
            return self._public_view(state), len(reconciled)


def build_market_sync_executor(
    database,
    *,
    settings=None,
    cache_dir: Path | None = None,
    provider_factory=None,
    mode: str = "incremental",
) -> BatchExecutor:
    """Wrap `MarketDataSyncService` using the repository's real `AkShareProvider` config.

    - `mode="incremental"`: preserves `resume=True` checkpoint recovery.
    - `mode="resync"`: passes `resume=False` so a brand-new `sync_batch` genuinely re-fetches
      every partition instead of reusing an already published historical batch.
    - Never counts rows from a resumed published batch as newly written rows.
    """
    from datetime import date as _date

    from ai_quant_assistant.config import Settings
    from ai_quant_assistant.domain.models import DataSyncSpec
    from ai_quant_assistant.storage.sync_service import MarketDataSyncService

    if mode not in ("incremental", "resync"):
        raise ValueError("同步模式仅支持 incremental（增量补齐）或 resync（重新同步）")

    resolved_settings = settings or Settings(data_dir=database.layout.root)
    resolved_cache = (
        Path(cache_dir) if cache_dir else (resolved_settings.cache_dir / "heat-backfill")
    )

    def _run_batch(symbols: list[str], start_date: str, end_date: str) -> dict[str, Any]:
        if provider_factory is not None:
            provider = provider_factory()
        else:
            from ai_quant_assistant.providers.akshare_provider import AkShareProvider

            provider = AkShareProvider(
                cache_dir=resolved_cache,
                retries=resolved_settings.akshare_retries,
                timeout_seconds=resolved_settings.akshare_timeout_seconds,
                refresh=True,
            )
        svc = MarketDataSyncService(
            database=database,
            layout=database.layout,
            provider=provider,
        )
        sd = _date.fromisoformat(start_date)
        ed = _date.fromisoformat(end_date)
        spec = DataSyncSpec(
            start_date=sd,
            end_date=ed,
            symbols=tuple(symbols),
            adjustments=("qfq",),
            resume=(mode != "resync"),
        )
        res = svc.run(spec)
        batch_id = res.get("batch_id")
        resumed = bool(res.get("resumed"))
        if mode == "resync" and resumed:
            raise RuntimeError("重新同步意外复用了历史批次，已中止以避免误计新增写入")
        reused_published = resumed and res.get("status") == "published"
        failed: dict[str, str] = {}
        skipped: dict[str, dict[str, Any]] = {}
        failed_partitions: dict[str, dict[str, Any]] = {}
        rows_written = 0
        seen_symbols: set[str] = set()
        sym_rows_published: dict[str, int] = {}
        sym_meta: dict[str, dict[str, Any]] = {}

        if symbols:
            try:
                with database.connect(read_only=True) as conn:
                    placeholders = ",".join("?" for _ in symbols)
                    meta_rows = conn.execute(
                        f"""
                        SELECT symbol, status, list_date, delist_date
                        FROM security_master
                        WHERE symbol IN ({placeholders})
                        """,
                        list(symbols),
                    ).fetchall()
                for sym, st, ld, dd in meta_rows:
                    sym_meta[str(sym)] = {"status": str(st or ""), "list_date": ld, "delist_date": dd}
            except Exception:  # noqa: BLE001
                sym_meta = {}

        if batch_id:
            with database.connect(read_only=True) as conn:
                part_rows = conn.execute(
                    """
                    SELECT s.symbol, p.partition_key, p.adjustment, p.start_date, p.end_date,
                           p.status, p.error, p.row_count
                    FROM sync_partition p
                    JOIN security_master s USING (security_id)
                    WHERE p.batch_id = ?
                    ORDER BY s.symbol, p.adjustment, p.start_date
                    """,
                    [batch_id],
                ).fetchall()
            sym_errors: dict[str, list[str]] = {}
            for sym, pkey, adj, pstart, pend, pstatus, perr, prow_cnt in part_rows:
                sym_str = str(sym)
                seen_symbols.add(sym_str)
                if pstatus == "published":
                    rc = int(prow_cnt or 0)
                    sym_rows_published[sym_str] = sym_rows_published.get(sym_str, 0) + rc
                    if not reused_published:
                        rows_written += rc
                else:
                    msg = str(perr or f"partition status={pstatus}")
                    cls = classify_backfill_skip(msg, status=str(pstatus))
                    meta = sym_meta.get(sym_str) or {}
                    if meta.get("status") == "suspended":
                        skipped[sym_str] = {
                            "classification": "suspended",
                            "reason": f"证券主表状态为停牌（{msg}）",
                        }
                        continue
                    if cls in ("new_ipo_insufficient", "suspended", "no_data"):
                        skipped[sym_str] = {
                            "classification": cls,
                            "reason": msg,
                        }
                        continue
                    failed_partitions[str(pkey)] = {
                        "symbol": sym_str,
                        "partition_key": str(pkey),
                        "adjustment": str(adj),
                        "start_date": pstart.isoformat()
                        if hasattr(pstart, "isoformat")
                        else str(pstart),
                        "end_date": pend.isoformat() if hasattr(pend, "isoformat") else str(pend),
                        "status": str(pstatus),
                        "error": msg,
                    }
                    sym_errors.setdefault(sym_str, []).append(f"{pkey}: {msg}")
            for sym_str, errs in sym_errors.items():
                if sym_str not in skipped:
                    failed[sym_str] = "; ".join(errs)

        # Classify published symbols with missing/short rows vs new IPO / suspended / no_data.
        for sym in seen_symbols:
            if sym in failed or sym in skipped:
                continue
            meta = sym_meta.get(sym) or {}
            pub_rows = sym_rows_published.get(sym, 0)
            if meta.get("status") == "suspended":
                skipped[sym] = {"classification": "suspended", "reason": "证券主表状态为停牌"}
                continue
            ld = meta.get("list_date")
            if ld is not None and ld > sd:
                listing_days = max(0, (ed - ld).days)
                if pub_rows == 0 or ld > sd:
                    skipped[sym] = {
                        "classification": "new_ipo_insufficient",
                        "reason": f"新股上市日 {ld.isoformat()} 晚于目标窗口起点 {sd.isoformat()}",
                        "listing_days": listing_days,
                    }
                    continue
            if pub_rows == 0 and not reused_published:
                skipped[sym] = {
                    "classification": "no_data",
                    "reason": "同步分区已发布但无有效行情记录（空数据）",
                }

        for sym in symbols:
            if sym not in seen_symbols and sym not in failed and sym not in skipped:
                meta = sym_meta.get(sym) or {}
                if meta.get("status") == "suspended":
                    skipped[sym] = {"classification": "suspended", "reason": "证券主表状态为停牌"}
                    continue
                err_msg = str(res.get("error") or "sync_partition missing for symbol")
                cls = classify_backfill_skip(err_msg)
                if cls in ("new_ipo_insufficient", "suspended", "no_data"):
                    skipped[sym] = {"classification": cls, "reason": err_msg}
                else:
                    failed[sym] = err_msg
                    failed_partitions[f"{sym}:missing"] = {
                        "symbol": sym,
                        "partition_key": f"{sym}:missing",
                        "status": "missing",
                        "error": err_msg,
                    }

        if res.get("status") != "published" and not failed and not skipped:
            err_msg = str(res.get("error") or f"sync batch status={res.get('status')}")
            for sym in symbols:
                failed[sym] = err_msg
                failed_partitions[f"{sym}:batch"] = {
                    "symbol": sym,
                    "partition_key": f"{sym}:batch",
                    "status": str(res.get("status") or "failed"),
                    "error": err_msg,
                }

        return {
            "batch_id": batch_id,
            "resumed": resumed,
            "rows_written": rows_written,
            "failed": failed,
            "skipped": skipped,
            "failed_partitions": failed_partitions,
        }

    return _run_batch
