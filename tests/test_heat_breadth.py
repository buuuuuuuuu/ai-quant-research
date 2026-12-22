from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from test_web_workbench import _settings

from ai_quant_assistant.api.app import create_app
from ai_quant_assistant.providers.market_heat import HeatFeed
from ai_quant_assistant.research.heat_breadth import compute_breadth
from ai_quant_assistant.storage.database import LocalDatabase
from ai_quant_assistant.storage.layout import DataLayout


def _weekdays(start: date, count: int) -> list[date]:
    days = []
    cur = start
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def test_breadth_fixed_sample_ma20_and_strict_high():
    # 4 stocks: 1 insufficient history, 3 valid (above, equal, below MA20) -> 1/3 = 33.3%, valid 3/4.
    universe = [
        dict(code="A", name="甲", industry="电子", change=2.0),
        dict(code="B", name="乙", industry="电子", change=0.0),
        dict(code="C", name="丙", industry="机械", change=-1.0),
        dict(code="D", name="新股", industry="机械", change=5.0),
    ]
    closes = {
        "A": [10.0] * 19 + [11.0],  # MA20 = 10.05 < 11.0 -> above
        "B": [10.0] * 20,  # MA20 = 10.0 == 10.0 -> NOT strictly above
        "C": [10.0] * 19 + [9.0],  # MA20 = 9.95 > 9.0 -> below
        "D": [10.0] * 10,  # insufficient
    }
    res = compute_breadth("2026-12-10", universe, closes, benchmark_change=0.5)
    assert res["ma20"]["numerator"] == 1
    assert res["ma20"]["denominator"] == 3
    assert res["ma20"]["rate"] == 33.3
    assert res["ma20"]["coverage"] == 75.0
    assert res["industry_breadth"]["total_count"] == 2
    assert res["industry_breadth"]["up_count"] == 2

    # Equal close to prior 251-day max must NOT count as new high.
    closes_hi = {"A": [10.0] * 251 + [10.0], "B": [10.0] * 251 + [10.01]}
    res_hi = compute_breadth(
        "2026-12-10",
        [dict(code="A", name="甲", change=0.0), dict(code="B", name="乙", change=0.1)],
        closes_hi,
    )
    assert res_hi["high252"]["count"] == 1 and res_hi["high252"]["denominator"] == 2


def test_suspended_stocks_excluded_from_all_indicators():
    # Suspended stock MUST NOT enter MA20, MA60, high252, low60, advance, or median!
    universe = [
        dict(code="A", name="正常股", industry="电子", change=1.0, trade_status="trading"),
        dict(code="S", name="停牌股", industry="电子", change=None, trade_status="suspended"),
    ]
    closes = {
        "A": [10.0] * 251 + [12.0],
        "S": [10.0] * 251 + [15.0],
    }
    res = compute_breadth("2026-12-10", universe, closes, benchmark_change=0.2)
    assert res["excluded_reasons"]["suspended"] == 1
    assert res["ma20"]["denominator"] == 1 and res["ma20"]["numerator"] == 1
    assert res["ma60"]["denominator"] == 1 and res["ma60"]["numerator"] == 1
    assert res["high252"]["denominator"] == 1 and res["high252"]["count"] == 1
    assert res["low60"]["denominator"] == 1
    assert res["advance"]["denominator"] == 1
    s_row = next(r for r in res["samples"] if r["code"] == "S")
    assert s_row["above_ma20"] is None
    assert s_row["above_ma60"] is None
    assert s_row["is_high252"] is None
    assert s_row["is_low60"] is None


def test_breadth_strict_low_and_divergence():
    closes = {
        "A": [10.0] * 59 + [10.0],  # equal -> False
        "B": [10.0] * 59 + [9.99],  # strictly lower -> True
    }
    res = compute_breadth(
        "2026-12-10",
        [dict(code="A", name="甲", change=-0.5), dict(code="B", name="乙", change=-1.0)],
        closes,
        benchmark_change=0.8,
    )
    assert res["low60"]["count"] == 1 and res["low60"]["denominator"] == 2
    assert res["median_change"] == -0.75
    assert res["index_up_median_down"] is True


def test_breadth_real_duckdb_schema_v23_integration(tmp_path):
    """Verify P0-1, P1-2, P1-3 against real DuckDB Schema v23 (no fake symbol/pct_chg columns)."""
    settings = _settings(tmp_path)
    db = LocalDatabase(
        path=settings.duckdb_path,
        layout=DataLayout.from_root(settings.data_dir),
    )
    db.initialize()
    days = _weekdays(date(2025, 1, 2), 65)
    target = days[-1]
    future_ipo_date = target + timedelta(days=5)

    with db.connect() as conn:
        for idx, d in enumerate(days):
            prev_d = days[idx - 1] if idx > 0 else None
            conn.execute(
                """INSERT INTO trading_calendar
                   (exchange, trade_date, is_open, previous_open_date, session_no, source, source_batch_id)
                   VALUES ('SSE', ?, true, ?, ?, 'akshare', 'b1')""",
                [d, prev_d, idx + 1],
            )
        # Securities:
        # 600001 active, above MA20/MA60, pit industry = 半导体
        # 600002 active ST, below MA20/MA60, 60d new low, master fallback industry = 化工
        # 600003 suspended on target day (volume = 0) -> MUST be excluded from ALL indicators!
        # 600004 listed in FUTURE -> MUST NOT enter target's universe!
        conn.executemany(
            """INSERT INTO security_master
               (security_id, symbol, exchange, name, list_date, delist_date, status, industry, source, source_batch_id)
               VALUES (?, ?, 'SSE', ?, ?, NULL, ?, ?, 'akshare', 'b1')""",
            [
                ("SSE.600001", "600001", "龙头科技", date(2020, 1, 1), "active", "电子"),
                ("SSE.600002", "600002", "*ST乙化", date(2020, 1, 1), "active", "化工"),
                ("SSE.600003", "600003", "停牌丙", date(2020, 1, 1), "active", "机械"),
                ("SSE.600004", "600004", "未来新股", future_ipo_date, "active", "医药"),
            ],
        )
        conn.execute(
            """INSERT INTO security_industry_history
               (record_id, security_id, classification_system, industry_code, industry_name,
                effective_from, effective_until, published_at, knowledge_time, history_mode, source, source_batch_id)
               VALUES ('r1', 'SSE.600001', 'sw', '270000', '半导体', '2024-01-01', NULL, ?, ?, 'verified_history', 'akshare', 'b1')""",
            [datetime(2024, 1, 1, 9, 0), datetime(2024, 1, 1, 9, 0)],
        )
        conn.execute(
            """INSERT INTO benchmark_master (benchmark_id, symbol, name, source, source_batch_id)
               VALUES ('bm_hs300', 'csi000300', '沪深300', 'akshare', 'b1')"""
        )

        bar_rows = []
        bm_rows = []
        for idx, d in enumerate(days):
            # CSI 300 rises +1.0% on target day while median stock falls -> divergence!
            bm_close = 3800.0 + idx * 2.0 + (39.0 if idx == len(days) - 1 else 0.0)
            bm_rows.append(("bm_hs300", d, bm_close, "akshare", "b1", "published"))

            # 600001: flat 10.0 until target=10.5 -> +5.0%, above MA20/MA60
            c1 = 10.0 if idx < len(days) - 1 else 10.5
            bar_rows.append(
                ("SSE.600001", d, "qfq", c1, c1, c1, c1, 1000.0, 10000.0, "b1", "published")
            )

            # 600002: flat 20.0 until target=18.0 -> -10.0%, below MA20/MA60 & strict 60d low
            c2 = 20.0 if idx < len(days) - 1 else 18.0
            bar_rows.append(
                ("SSE.600002", d, "qfq", c2, c2, c2, c2, 800.0, 14400.0, "b1", "published")
            )

            # 600003: volume = 0 on target day -> suspended!
            vol3 = 0.0 if idx == len(days) - 1 else 500.0
            bar_rows.append(
                (
                    "SSE.600003",
                    d,
                    "qfq",
                    15.0,
                    15.0,
                    15.0,
                    15.0,
                    vol3,
                    0.0 if vol3 == 0 else 7500.0,
                    "b1",
                    "published",
                )
            )

        conn.executemany(
            """INSERT INTO daily_bar
               (security_id, trade_date, adjustment, open, high, low, close, volume, amount, source_batch_id, quality_status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            bar_rows,
        )
        conn.executemany(
            """INSERT INTO benchmark_daily_bar
               (benchmark_id, trade_date, close, source, source_batch_id, quality_status)
               VALUES (?, ?, ?, ?, ?, ?)""",
            bm_rows,
        )

    with TestClient(create_app(settings)) as client:
        res = client.get(f"/api/v1/market-heat/breadth?day={target.isoformat()}&days=30")
        assert res.status_code == 200
        data = res.json()
        # Future stock 600004 MUST NOT appear in target universe!
        codes = {s["code"] for s in data["samples"]}
        assert "600004" not in codes
        assert codes == {"600001", "600002", "600003"}
        # Suspended 600003 excluded -> denominator is 2 (600001 & 600002)!
        assert data["excluded_reasons"]["suspended"] == 1
        assert data["ma20"]["denominator"] == 2 and data["ma20"]["numerator"] == 1
        assert data["ma20"]["rate"] == 50.0
        assert data["ma60"]["denominator"] == 2 and data["ma60"]["numerator"] == 1
        assert data["low60"]["denominator"] == 2 and data["low60"]["count"] == 1
        # PIT industry vs master fallback properly attributed!
        s1 = next(s for s in data["samples"] if s["code"] == "600001")
        s2 = next(s for s in data["samples"] if s["code"] == "600002")
        assert s1["industry"] == "半导体" and "security_industry_history" in s1["industry_source"]
        assert s2["industry"] == "化工" and s2["is_st"] is True
        # Benchmark divergence detected from real benchmark_daily_bar!
        assert data["benchmark_change"] is not None and data["benchmark_change"] > 0
        assert data["median_change"] == -2.5
        assert data["index_up_median_down"] is True
        # Backfill plan reflects real coverage & confirms cleanly!
        assert data["backfill_plan"]["available_days"] == 65
        assert data["backfill_plan"]["missing_to_target"] == 252 - 65
        assert (
            client.post("/api/v1/market-heat/breadth/backfill", json={"confirm": False}).status_code
            == 422
        )
        bf = client.post(
            "/api/v1/market-heat/breadth/backfill", json={"confirm": True, "batch_size": 50}
        ).json()
        assert bf["status"] == "planned" and bf["plan"]["batch_size"] == 50


def test_breadth_api_demo_readonly_and_auth(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    monkeypatch.setattr(HeatFeed, "request", lambda *a, **kw: pytest.fail("read triggered network"))
    with TestClient(create_app(settings)) as client:
        page = client.get("/market/heat/breadth?demo=true")
        assert page.status_code == 200 and "市场广度" in page.text
        data = client.get("/api/v1/market-heat/breadth?demo=true&days=30").json()
        assert data["demo"] is True and data["ma20"]["denominator"] > 0
        assert data["high252"]["denominator"] > 0
        assert any(r["index_up_median_down"] for r in data["history"])

        empty = client.get("/api/v1/market-heat/breadth").json()
        assert empty["ma20"]["rate"] is None and empty["dates"] == []

    from test_platform_operations import _settings as auth_settings

    sec = auth_settings(tmp_path / "auth", web_password="pw", web_session_secret="sec")
    with TestClient(create_app(sec)) as c:
        assert c.get("/market/heat/breadth", follow_redirects=False).status_code == 303
        assert c.get("/api/v1/market-heat/breadth").status_code == 401
        assert (
            c.post("/api/v1/market-heat/breadth/backfill", json={"confirm": True}).status_code
            == 401
        )
