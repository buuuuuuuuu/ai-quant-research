"""Resumable, lock-protected checkpoint store for batched historical daily-bar backfill."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from ai_quant_assistant.providers.market_heat import SHANGHAI
from ai_quant_assistant.storage.locks import InterProcessFileLock

BatchExecutor = Callable[[list[str], str, str], dict[str, Any] | int]


def _now_iso() -> str:
    return datetime.now(SHANGHAI).isoformat(timespec="seconds")


class HeatBackfillStore:
    """Persist explicit confirmation & per-batch progress for historical qfq daily-bar backfill."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.state_path = self.root / "backfill_state.json"
        self.lock_path = self.root / ".backfill.lock"

    def _default_state(self) -> dict[str, Any]:
        return dict(
            status="idle",
            confirmed=False,
            price_basis="qfq",
            batch_size=50,
            target_days=252,
            start_date=None,
            end_date=None,
            total_symbols=0,
            pending_symbols=[],
            completed_symbols=[],
            failed_symbols={},
            batches=[],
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

    def read(self) -> dict[str, Any]:
        state = self._read_unlocked()
        return self._public_view(state)

    @staticmethod
    def _public_view(state: dict[str, Any]) -> dict[str, Any]:
        total = int(state.get("total_symbols") or 0)
        done = len(state.get("completed_symbols") or [])
        pending = len(state.get("pending_symbols") or [])
        failed = len(state.get("failed_symbols") or {})
        batch_size = max(1, int(state.get("batch_size") or 50))
        return dict(
            status=state.get("status", "idle"),
            confirmed=bool(state.get("confirmed")),
            price_basis=state.get("price_basis", "qfq"),
            batch_size=batch_size,
            target_days=int(state.get("target_days") or 252),
            start_date=state.get("start_date"),
            end_date=state.get("end_date"),
            total_symbols=total,
            completed_count=done,
            pending_count=pending,
            failed_count=failed,
            failed_symbols=sorted((state.get("failed_symbols") or {}).keys())[:50],
            remaining_batches=(pending + batch_size - 1) // batch_size if pending > 0 else 0,
            completed_batches=len(state.get("batches") or []),
            last_batch=(state.get("batches") or [])[-1] if state.get("batches") else None,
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
    ) -> dict[str, Any]:
        """Save an explicit, confirmed backfill checkpoint without initiating network calls."""
        if not (10 <= batch_size <= 200):
            raise ValueError("每批数量必须在 10 到 200 之间")
        deduped = list(dict.fromkeys(str(s).strip() for s in symbols if str(s).strip()))
        self.root.mkdir(parents=True, exist_ok=True)
        lock = InterProcessFileLock(self.lock_path, description="历史日线补齐计划锁忙")
        with lock.hold(timeout_seconds=0):
            state = dict(
                status="planned" if deduped else "complete",
                confirmed=True,
                price_basis="qfq",
                batch_size=batch_size,
                target_days=target_days,
                start_date=start_date,
                end_date=end_date,
                total_symbols=len(deduped),
                pending_symbols=deduped,
                completed_symbols=[],
                failed_symbols={},
                batches=[],
                updated_at=_now_iso(),
            )
            self._write_unlocked(state)
            return self._public_view(state)

    def run_next_batch(
        self,
        *,
        executor: BatchExecutor,
        max_batches: int = 1,
        retry_only: bool = False,
    ) -> dict[str, Any]:
        """Execute up to `max_batches` bounded incremental batches, persisting after each.

        Failed symbols ALWAYS remain in `failed_symbols` AND stay eligible in `pending_symbols`
        (prioritized at the front) until retried successfully. `status` is NEVER `complete`
        while any symbol remains in `failed_symbols` or `pending_symbols` (P0-2).
        """
        if max_batches < 1 or max_batches > 10:
            raise ValueError("单次执行批次数必须在 1 到 10 之间")
        self.root.mkdir(parents=True, exist_ok=True)
        lock = InterProcessFileLock(
            self.lock_path, description="历史日线补齐任务正在运行，请勿并发触发"
        )
        with lock.hold(timeout_seconds=0):
            state = self._read_unlocked()
            if not state.get("confirmed"):
                raise ValueError("补齐计划尚未确认，请先确认计划")
            pending: list[str] = list(state.get("pending_symbols") or [])
            completed: list[str] = list(state.get("completed_symbols") or [])
            completed_set = set(completed)
            failed: dict[str, str] = dict(state.get("failed_symbols") or {})
            batches: list[dict[str, Any]] = list(state.get("batches") or [])

            if not pending and not failed:
                state["status"] = "complete"
                self._write_unlocked(state)
                return self._public_view(state)

            batch_size = max(1, int(state.get("batch_size") or 50))
            start_date = str(state.get("start_date") or "")
            end_date = str(state.get("end_date") or "")

            for _ in range(max_batches):
                if retry_only:
                    if not failed:
                        break
                    chunk = list(failed.keys())[:batch_size]
                    chunk_set = set(chunk)
                    rest = [s for s in pending if s not in chunk_set]
                else:
                    if not pending and not failed:
                        break
                    if not pending and failed:
                        chunk = list(failed.keys())[:batch_size]
                        rest = []
                    else:
                        chunk = pending[:batch_size]
                        rest = pending[batch_size:]

                batch_no = len(batches) + 1
                started_at = _now_iso()
                state["status"] = "running"
                self._write_unlocked(state)
                try:
                    outcome = executor(chunk, start_date, end_date)
                    if isinstance(outcome, int):
                        rows_written = outcome
                        batch_failed: dict[str, str] = {}
                    else:
                        rows_written = int((outcome or {}).get("rows_written") or 0)
                        batch_failed = {
                            str(k): str(v) for k, v in ((outcome or {}).get("failed") or {}).items()
                        }
                    succeeded = [s for s in chunk if s not in batch_failed]
                    for sym in succeeded:
                        failed.pop(sym, None)
                        if sym not in completed_set:
                            completed.append(sym)
                            completed_set.add(sym)
                    for sym, err in batch_failed.items():
                        failed[sym] = err
                    # Keep failed symbols at the front of pending so the next run retries ONLY them!
                    failed_list = list(batch_failed.keys())
                    rest_dedup = [s for s in rest if s not in batch_failed]
                    pending = failed_list + rest_dedup

                    b_status = "partial" if batch_failed else "ok"
                    batches.append(
                        dict(
                            batch_no=batch_no,
                            retry_only=retry_only,
                            symbols_count=len(chunk),
                            succeeded_count=len(succeeded),
                            failed_count=len(batch_failed),
                            rows_written=rows_written,
                            status=b_status,
                            started_at=started_at,
                            finished_at=_now_iso(),
                            error="; ".join(f"{k}:{v}" for k, v in list(batch_failed.items())[:5])
                            or None,
                        )
                    )
                except Exception as exc:
                    # Keep chunk in pending and failed so retries target it cleanly.
                    for sym in chunk:
                        failed[sym] = str(exc)
                    batches.append(
                        dict(
                            batch_no=batch_no,
                            retry_only=retry_only,
                            symbols_count=len(chunk),
                            succeeded_count=0,
                            failed_count=len(chunk),
                            rows_written=0,
                            status="failed",
                            started_at=started_at,
                            finished_at=_now_iso(),
                            error=str(exc),
                        )
                    )
                    state["pending_symbols"] = pending
                    state["completed_symbols"] = completed
                    state["failed_symbols"] = failed
                    state["batches"] = batches
                    state["status"] = "partial" if completed else "failed"
                    self._write_unlocked(state)
                    return self._public_view(state)

                state["pending_symbols"] = pending
                state["completed_symbols"] = completed
                state["failed_symbols"] = failed
                state["batches"] = batches
                if failed or pending:
                    state["status"] = "partial" if (completed or not failed) else "failed"
                else:
                    state["status"] = "complete"
                self._write_unlocked(state)

            return self._public_view(state)


def build_market_sync_executor(database, *, provider_factory=None) -> BatchExecutor:
    """Wrap the repository's existing `MarketDataSyncService` as a bounded batch executor."""
    from datetime import date as _date

    from ai_quant_assistant.domain.models import DataSyncSpec
    from ai_quant_assistant.storage.sync_service import MarketDataSyncService

    def _run_batch(symbols: list[str], start_date: str, end_date: str) -> dict[str, Any]:
        if provider_factory is not None:
            provider = provider_factory()
        else:
            from ai_quant_assistant.providers.akshare_provider import AkShareProvider

            provider = AkShareProvider()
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
            resume=True,
        )
        res = svc.run(spec)
        errs = list(res.get("errors") or [])
        failed: dict[str, str] = {}
        for e in errs:
            if isinstance(e, dict) and e.get("symbol"):
                failed[str(e["symbol"])] = str(e.get("error") or e.get("message") or e)
            elif isinstance(e, str):
                for s in symbols:
                    if s in e:
                        failed[s] = e
        rows_written = int(res.get("published_rows") or res.get("row_count") or 0)
        return {"rows_written": rows_written, "failed": failed}

    return _run_batch
