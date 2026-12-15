"""Read-only, local snapshots for the terminal landing page."""

import json
from datetime import date
from math import isfinite

from fastapi import APIRouter

from ai_quant_assistant.api.run_center import RunCenter
from ai_quant_assistant.providers.gold_history import GoldHistory

INDEXES = {"000300": "沪深300", "000905": "中证500", "000852": "中证1000"}


def number(value):
    try:
        value = float(value)
        return value if isfinite(value) else None
    except (ValueError, TypeError, OverflowError):
        return None


def points(rows):
    return [{"date": str(day), "close": number(close)} for day, close in rows]


def terminal_router(database, cache_dir, factor, daily):
    router = APIRouter(prefix="/api/v1/terminal", tags=["terminal"])
    history = RunCenter(database)
    gold = GoldHistory(cache_dir)

    @router.get("/market")
    def market():
        indexes = {code: [] for code in INDEXES}
        stocks = []
        if database.path.is_file():
            with database.connect(read_only=True) as con:
                # Select one published series per instrument; never splice providers.
                rows = con.execute("""
                    WITH candidates AS (
                        SELECT m.symbol, right(m.symbol,6) AS code, b.trade_date, b.close,
                               max(b.trade_date) OVER (PARTITION BY m.symbol) AS last_day
                        FROM published_benchmark_daily_bar b JOIN benchmark_master m USING(benchmark_id)
                        WHERE regexp_full_match(lower(m.symbol),'(csi|sh)?(000300|000905|000852)')
                    )
                    SELECT code,trade_date,close FROM candidates
                    QUALIFY dense_rank() OVER (PARTITION BY code ORDER BY last_day DESC,symbol)=1
                    ORDER BY trade_date
                """).fetchall()
                for code, day, close in rows:
                    indexes[code].append((day, close))
                rows = con.execute("""
                    WITH watch AS (
                        SELECT m.security_id,s.symbol,s.name,m.display_order
                        FROM stock_pool p JOIN stock_pool_member m USING(pool_id)
                        JOIN security_master s USING(security_id)
                        WHERE p.is_default AND p.status='active'
                        ORDER BY m.display_order,s.symbol LIMIT 6
                    )
                    SELECT w.symbol,w.name,b.trade_date,b.close FROM watch w
                    LEFT JOIN published_daily_bar b ON w.security_id=b.security_id AND b.adjustment='none'
                    QUALIFY row_number() OVER (PARTITION BY w.security_id ORDER BY b.trade_date DESC)<=2
                    ORDER BY w.display_order,w.symbol,b.trade_date
                """).fetchall()
                for symbol, name, day, close in rows:
                    if not stocks or stocks[-1]["symbol"] != symbol:
                        stocks.append({"symbol": symbol, "name": name, "series": []})
                    if day:
                        stocks[-1]["series"].extend(points([(day, close)]))
        quotes = [
            {"symbol": code, "name": name, "series": points(indexes[code])}
            for code, name in INDEXES.items()
        ]
        try:
            prices = gold.read()["closes"]
            series = points(sorted((date.fromisoformat(k), v) for k, v in prices.items()))
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            series = []
        quotes.append({"symbol": "Au99.99", "name": "黄金 Au99.99", "series": series})
        return {"quotes": quotes, "stocks": stocks}

    @router.get("/recent")
    def recent():
        if not database.path.is_file():
            return []
        result = []
        for row in history.latest_backtests():
            repo = daily if row["kind"] == "daily_signal" else factor
            item = {k: row[k] for k in ("label", "start_date", "end_date", "detail_url", "run_id")}
            result.append(item)
            try:
                directory = repo.run_dir(row["run_id"])
                metrics = json.loads((directory / "metrics.json").read_text(encoding="utf-8"))
                for key in ("total_return", "max_drawdown", "sharpe_ratio"):
                    item[key] = number(metrics.get(key))
                nav = repo._records(directory / "daily_nav.csv", limit=64, downsample=True)
                item["curve"] = [number(p.get("portfolio_nav")) for p in nav]
            except (KeyError, OSError, ValueError, AttributeError, TypeError):
                # Missing historical files must not hide the indexed run.
                continue
        return result

    return router
