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
            mode="incremental",
            price_basis="qfq",
            batch_size=50,
            target_days=252,
            start_date=None,
            end_date=None,
            total_symbols=0,
            pending_symbols=[],
            completed_symbols=[],
            failed_symbols={},
            failed_partitions={},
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
        failed_parts = dict(state.get("failed_partitions") or {})
        batch_size = max(1, int(state.get("batch_size") or 50))
        return dict(
            status=state.get("status", "idle"),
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
            failed_count=failed,
            failed_symbols=sorted((state.get("failed_symbols") or {}).keys()),
            failed_partition_count=len(failed_parts),
            failed_partitions=failed_parts,
            remaining_batches=(pending + batch_size - 1) // batch_size if pending > 0 else 0,
            retry_batches=(failed + batch_size - 1) // batch_size if failed > 0 else 0,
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
        mode: str = "incremental",
    ) -> dict[str, Any]:
        """Save an explicit, confirmed backfill checkpoint without initiating network calls."""
        if not (10 <= batch_size <= 200):
            raise ValueError("每批数量必须在 10 到 200 之间")
        if mode not in ("incremental", "resync"):
            raise ValueError("同步模式仅支持 incremental（增量补齐）或 resync（重新同步）")
        deduped = list(dict.fromkeys(str(s).strip() for s in symbols if str(s).strip()))
        if not deduped:
            raise ValueError("待补齐证券范围为空，未覆盖已有补齐计划")
        self.root.mkdir(parents=True, exist_ok=True)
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
                failed_symbols={},
                failed_partitions={},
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

        Queue separation guarantee:
        - Normal execution (`retry_only=False`) ALWAYS prioritizes unattempted `pending_symbols`.
        - Failed symbols stay strictly inside the independent `failed_symbols` / `failed_partitions`
          retry queue and are NEVER prepended back onto `pending_symbols`.
        - `status` is NEVER `complete` while any symbol or partition remains unresolved.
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
            failed_parts: dict[str, dict[str, Any]] = dict(state.get("failed_partitions") or {})
            batches: list[dict[str, Any]] = list(state.get("batches") or [])

            if not pending and not failed and not failed_parts:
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
                self._write_unlocked(state)
                try:
                    outcome = executor(chunk, start_date, end_date)
                    if isinstance(outcome, int):
                        rows_written = outcome
                        batch_failed: dict[str, str] = {}
                        batch_failed_parts: dict[str, dict[str, Any]] = {}
                    else:
                        rows_written = int((outcome or {}).get("rows_written") or 0)
                        batch_failed = {
                            str(k): str(v) for k, v in ((outcome or {}).get("failed") or {}).items()
                        }
                        raw_fp = (outcome or {}).get("failed_partitions") or {}
                        batch_failed_parts = {
                            str(pk): (
                                dict(info) if isinstance(info, dict) else {"error": str(info)}
                            )
                            for pk, info in raw_fp.items()
                        }
                        for pk, info in batch_failed_parts.items():
                            psym = str(info.get("symbol") or "").strip()
                            if psym and psym not in batch_failed:
                                batch_failed[psym] = str(
                                    info.get("error") or f"partition failed: {pk}"
                                )

                    succeeded = [s for s in chunk if s not in batch_failed]
                    for sym in succeeded:
                        failed.pop(sym, None)
                        for pk in [
                            k for k, v in failed_parts.items() if str(v.get("symbol") or "") == sym
                        ]:
                            failed_parts.pop(pk, None)
                        if sym not in completed_set:
                            completed.append(sym)
                            completed_set.add(sym)
                    for sym, err in batch_failed.items():
                        failed[sym] = err
                        for pk in [
                            k for k, v in failed_parts.items() if str(v.get("symbol") or "") == sym
                        ]:
                            failed_parts.pop(pk, None)
                    for pk, info in batch_failed_parts.items():
                        failed_parts[pk] = info
                    if batch_failed:
                        failed_set = set(batch_failed.keys())
                        completed = [s for s in completed if s not in failed_set]
                        completed_set = set(completed)

                    # Keep failed symbols ONLY in the independent retry queue; never prepend to pending.
                    pending = [s for s in rest if s not in batch_failed and s not in chunk_set]

                    b_status = "partial" if batch_failed else "ok"
                    batches.append(
                        dict(
                            batch_no=batch_no,
                            retry_only=retry_only,
                            symbols_count=len(chunk),
                            succeeded_count=len(succeeded),
                            failed_count=len(batch_failed),
                            failed_partition_count=len(batch_failed_parts),
                            rows_written=rows_written,
                            status=b_status,
                            started_at=started_at,
                            finished_at=_now_iso(),
                            error="; ".join(f"{k}:{v}" for k, v in list(batch_failed.items())[:5])
                            or None,
                        )
                    )
                except Exception as exc:
                    for sym in chunk:
                        failed[sym] = str(exc)
                        failed_parts[f"{sym}:batch"] = {
                            "symbol": sym,
                            "status": "batch_failed",
                            "error": str(exc),
                        }
                    failed_set = set(chunk)
                    completed = [s for s in completed if s not in failed_set]
                    # Do NOT put failed chunk back into pending; keep unattempted symbols in order.
                    pending = [s for s in rest if s not in failed_set]
                    batches.append(
                        dict(
                            batch_no=batch_no,
                            retry_only=retry_only,
                            symbols_count=len(chunk),
                            succeeded_count=0,
                            failed_count=len(chunk),
                            failed_partition_count=len(chunk),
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
                    state["failed_partitions"] = failed_parts
                    state["batches"] = batches
                    state["status"] = "partial" if completed else "failed"
                    self._write_unlocked(state)
                    return self._public_view(state)

                state["pending_symbols"] = pending
                state["completed_symbols"] = completed
                state["failed_symbols"] = failed
                state["failed_partitions"] = failed_parts
                state["batches"] = batches
                if failed or failed_parts or pending:
                    state["status"] = "partial" if (completed or not failed) else "failed"
                else:
                    state["status"] = "complete"
                self._write_unlocked(state)

            return self._public_view(state)

    def reconcile_covered(self, covered_symbols: set[str]) -> tuple[dict[str, Any], int]:
        """Reconcile an incremental checkpoint against fresh DB coverage before execution.

        Moves symbols already covered in the target window out of `pending_symbols` and
        `failed_symbols`/`failed_partitions` into `completed_symbols`. Leaves `resync` plans
        untouched. Returns `(public_state, skipped_count)`.
        """
        self.root.mkdir(parents=True, exist_ok=True)
        lock = InterProcessFileLock(
            self.lock_path, description="历史日线补齐任务正在运行，请勿并发触发"
        )
        with lock.hold(timeout_seconds=0):
            state = self._read_unlocked()
            if (
                not state.get("confirmed")
                or str(state.get("mode") or "incremental") != "incremental"
            ):
                return self._public_view(state), 0
            covered = {str(s).strip() for s in covered_symbols if str(s).strip()}
            if not covered:
                return self._public_view(state), 0

            pending = list(state.get("pending_symbols") or [])
            completed = list(state.get("completed_symbols") or [])
            completed_set = set(completed)
            failed = dict(state.get("failed_symbols") or {})
            failed_parts = dict(state.get("failed_partitions") or {})

            skipped: set[str] = set()
            new_pending = []
            for sym in pending:
                if sym in covered:
                    skipped.add(sym)
                else:
                    new_pending.append(sym)
            for sym in list(failed.keys()):
                if sym in covered:
                    skipped.add(sym)
                    failed.pop(sym, None)
                    for pk in [
                        k for k, v in failed_parts.items() if str(v.get("symbol") or "") == sym
                    ]:
                        failed_parts.pop(pk, None)

            if not skipped:
                return self._public_view(state), 0

            for sym in sorted(skipped):
                if sym not in completed_set:
                    completed.append(sym)
                    completed_set.add(sym)
            state["pending_symbols"] = new_pending
            state["completed_symbols"] = completed
            state["failed_symbols"] = failed
            state["failed_partitions"] = failed_parts
            if not new_pending and not failed and not failed_parts:
                state["status"] = "complete"
            elif completed:
                state["status"] = "partial"
            self._write_unlocked(state)
            return self._public_view(state), len(skipped)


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
        failed_partitions: dict[str, dict[str, Any]] = {}
        rows_written = 0
        seen_symbols: set[str] = set()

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
                    if not reused_published:
                        rows_written += int(prow_cnt or 0)
                else:
                    msg = str(perr or f"partition status={pstatus}")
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
                failed[sym_str] = "; ".join(errs)

        for sym in symbols:
            if sym not in seen_symbols and sym not in failed:
                err_msg = str(res.get("error") or "sync_partition missing for symbol")
                failed[sym] = err_msg
                failed_partitions[f"{sym}:missing"] = {
                    "symbol": sym,
                    "partition_key": f"{sym}:missing",
                    "status": "missing",
                    "error": err_msg,
                }

        if res.get("status") != "published" and not failed:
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
            "failed_partitions": failed_partitions,
        }

    return _run_batch
