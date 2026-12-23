"""Bounded CLI runner for Phase-06 configurable heat archive schedules.

Reads `cache/market-archive-v1/schedules.json` (all 5 tasks default to disabled).
Never modifies DuckDB Schema or existing `daily_sync_schedule` settings.

Usage:
    python scripts/run_heat_schedule.py \
        --data-dir /var/lib/ai-quant/data \
        --cache-dir /var/lib/ai-quant/data/cache \
        --once
    python scripts/run_heat_schedule.py \
        --data-dir /var/lib/ai-quant/data \
        --cache-dir /var/lib/ai-quant/data/cache \
        --loop --interval 60
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import datetime
from pathlib import Path

from ai_quant_assistant.api.heat_research_routes import load_open_days_verified
from ai_quant_assistant.providers.market_heat import SHANGHAI
from ai_quant_assistant.storage.database import LocalDatabase
from ai_quant_assistant.storage.heat_schedule import build_schedule_handlers
from ai_quant_assistant.storage.layout import DataLayout
from ai_quant_assistant.storage.live_opinion import LiveOpinionStore
from ai_quant_assistant.storage.market_heat import HeatStore


def run_once(data_dir: Path, cache_dir: Path) -> dict:
    now = datetime.now(SHANGHAI)
    today = now.date().isoformat()
    db = LocalDatabase(path=data_dir / "catalog.duckdb", layout=DataLayout.from_root(data_dir))
    open_days, cal_ok = load_open_days_verified(db, today, today)
    is_trading_day: bool | None = (
        (today in open_days) if (open_days is not None and cal_ok) else None
    )

    store = HeatStore(cache_dir)
    live = LiveOpinionStore(store)
    handlers = build_schedule_handlers(store, live_opinion=live)
    results = store.schedules.tick(now=now, is_trading_day=is_trading_day, handlers=handlers)
    return {
        "checked_at": now.isoformat(timespec="seconds"),
        "date": today,
        "is_trading_day": is_trading_day,
        "executed_count": len(results),
        "results": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="执行到期且已启用的市场热度归档调度任务")
    parser.add_argument("--data-dir", required=True, help="AI_QUANT_DATA_DIR 路径")
    parser.add_argument("--cache-dir", required=True, help="AI_QUANT_CACHE_DIR 路径")
    parser.add_argument("--once", action="store_true", help="检查并执行一次当前到期任务")
    parser.add_argument("--loop", action="store_true", help="常驻轮询执行到期任务")
    parser.add_argument("--interval", type=int, default=60, help="轮询间隔秒数（默认 60）")
    args = parser.parse_args()

    data_dir = Path(args.data_dir)
    cache_dir = Path(args.cache_dir)
    if args.loop and not args.once:
        interval = max(15, int(args.interval))
        while True:
            payload = run_once(data_dir, cache_dir)
            if payload["executed_count"] > 0:
                print(json.dumps(payload, ensure_ascii=False), flush=True)
            time.sleep(interval)
    else:
        print(json.dumps(run_once(data_dir, cache_dir), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
