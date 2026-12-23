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


def test_breadth_strict_calendar_window_no_backfill_and_pit_rules(tmp_path):
    """P0-2/P0-3:
    1) A 1-day missing/zero-volume bar inside MA20 window MUST NOT be bridged with older bars.
    2) Current security_master.status='suspended' MUST NOT alter historical bars with volume > 0.
    3) security_industry_history row with knowledge_time > selected MUST NOT leak into selected.
    """
    settings = _settings(tmp_path)
    db = LocalDatabase(
        path=settings.duckdb_path,
        layout=DataLayout.from_root(settings.data_dir),
    )
    db.initialize()
    days = _weekdays(date(2025, 1, 2), 25)
    target = days[-1]
    gap_day = days[-5]
    future_kt = datetime.combine(target + timedelta(days=3), datetime.min.time())

    with db.connect() as conn:
        for idx, d in enumerate(days):
            prev_d = days[idx - 1] if idx > 0 else None
            conn.execute(
                """INSERT INTO trading_calendar
                   (exchange, trade_date, is_open, previous_open_date, session_no, source, source_batch_id)
                   VALUES ('SSE', ?, true, ?, ?, 'akshare', 'b1')""",
                [d, prev_d, idx + 1],
            )
        conn.executemany(
            """INSERT INTO security_master
               (security_id, symbol, exchange, name, list_date, delist_date, status, industry, source, source_batch_id)
               VALUES (?, ?, 'SSE', ?, ?, NULL, ?, ?, 'akshare', 'b1')""",
            [
                # 600010: full 25 consecutive bars, current master status='suspended' (MUST STILL COUNT!)
                ("SSE.600010", "600010", "历史正常股", date(2020, 1, 1), "suspended", "电子"),
                # 600011: 24 active bars, 1 missing bar on gap_day (MUST BE EXCLUDED from MA20!)
                ("SSE.600011", "600011", "缺口股", date(2020, 1, 1), "active", "化工"),
                # 600012: 24 active bars, volume=0 on gap_day (MUST BE EXCLUDED from MA20!)
                ("SSE.600012", "600012", "停牌缺口股", date(2020, 1, 1), "active", "机械"),
            ],
        )
        # Future knowledge_time industry row for 600010 MUST NOT leak into target!
        conn.execute(
            """INSERT INTO security_industry_history
               (record_id, security_id, classification_system, industry_code, industry_name,
                effective_from, effective_until, published_at, knowledge_time, history_mode, source, source_batch_id)
               VALUES ('r_future', 'SSE.600010', 'sw', '270000', '未来泄漏行业', '2024-01-01', NULL, ?, ?, 'verified_history', 'akshare', 'b1')""",
            [datetime(2024, 1, 1, 9, 0), future_kt],
        )
        bar_rows = []
        for idx, d in enumerate(days):
            c1 = 10.0 if idx < len(days) - 1 else 11.0
            bar_rows.append(
                ("SSE.600010", d, "qfq", c1, c1, c1, c1, 1000.0, 10000.0, "b1", "published")
            )
            if d != gap_day:
                bar_rows.append(
                    ("SSE.600011", d, "qfq", c1, c1, c1, c1, 1000.0, 10000.0, "b1", "published")
                )
            vol3 = 0.0 if d == gap_day else 1000.0
            bar_rows.append(
                (
                    "SSE.600012",
                    d,
                    "qfq",
                    c1,
                    c1,
                    c1,
                    c1,
                    vol3,
                    0.0 if vol3 == 0 else 10000.0,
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

    with TestClient(create_app(settings)) as client:
        data = client.get(f"/api/v1/market-heat/breadth?day={target.isoformat()}&days=7").json()
        assert data["calendar_verified"] is True
        # ONLY 600010 has 20 strictly consecutive trading bars!
        assert data["ma20"]["denominator"] == 1
        assert data["ma20"]["numerator"] == 1
        assert data["ma20"]["rate"] == 100.0
        s10 = next(s for s in data["samples"] if s["code"] == "600010")
        s11 = next(s for s in data["samples"] if s["code"] == "600011")
        s12 = next(s for s in data["samples"] if s["code"] == "600012")
        assert s10["trade_status"] == "trading" and s10["above_ma20"] is True
        # Future knowledge_time row MUST NOT leak!
        assert s10["industry"] == "电子"
        assert "当前快照" in s10["industry_source"]
        assert s11["above_ma20"] is None
        assert s12["above_ma20"] is None


def test_breadth_pauses_when_calendar_broken(tmp_path):
    """P0-2: Broken trading_calendar chain MUST pause MA20/MA60/high252/low60."""
    settings = _settings(tmp_path)
    db = LocalDatabase(
        path=settings.duckdb_path,
        layout=DataLayout.from_root(settings.data_dir),
    )
    db.initialize()
    days = _weekdays(date(2025, 1, 2), 25)
    target = days[-1]
    drop_idx = 20

    with db.connect() as conn:
        for idx, d in enumerate(days):
            if idx == drop_idx:
                continue  # Create a chain break!
            prev_d = days[idx - 1] if idx > 0 else None
            conn.execute(
                """INSERT INTO trading_calendar
                   (exchange, trade_date, is_open, previous_open_date, session_no, source, source_batch_id)
                   VALUES ('SSE', ?, true, ?, ?, 'akshare', 'b1')""",
                [d, prev_d, idx + 1],
            )
        conn.execute(
            """INSERT INTO security_master
               (security_id, symbol, exchange, name, list_date, delist_date, status, industry, source, source_batch_id)
               VALUES ('SSE.600020', '600020', 'SSE', '测试股', '2020-01-01', NULL, 'active', '电子', 'akshare', 'b1')"""
        )
        conn.executemany(
            """INSERT INTO daily_bar
               (security_id, trade_date, adjustment, open, high, low, close, volume, amount, source_batch_id, quality_status)
               VALUES ('SSE.600020', ?, 'qfq', 10.0, 10.0, 10.0, 10.0, 1000.0, 10000.0, 'b1', 'published')""",
            [(d,) for d in days],
        )

    with TestClient(create_app(settings)) as client:
        data = client.get(f"/api/v1/market-heat/breadth?day={target.isoformat()}&days=7").json()
        assert data["calendar_verified"] is False
        assert data["ma20"]["rate"] is None and data["ma20"]["denominator"] == 0
        assert data["ma60"]["rate"] is None and data["high252"]["rate"] is None
        assert "断链" in data["note"]


def test_breadth_backfill_batched_checkpoint_and_resume(tmp_path):
    """P1-5: Confirm -> bounded incremental batch -> partial checkpoint -> failure retry -> complete."""
    from ai_quant_assistant.storage.heat_backfill import HeatBackfillStore

    bf = HeatBackfillStore(tmp_path / "archive")
    symbols = [f"{600000 + i:06d}" for i in range(25)]
    st0 = bf.confirm_plan(
        symbols=symbols, start_date="2025-01-01", end_date="2025-12-31", batch_size=10
    )
    assert st0["status"] == "planned" and st0["remaining_batches"] == 3

    calls = []

    def exec_ok(chunk, sd, ed):
        calls.append(list(chunk))
        return {"rows_written": len(chunk) * 20, "failed": {}}

    st1 = bf.run_next_batch(executor=exec_ok, max_batches=1)
    assert st1["status"] == "partial" and st1["completed_count"] == 10
    assert st1["pending_count"] == 15 and st1["remaining_batches"] == 2

    # Simulate transient failure: chunk MUST stay in pending for retry.
    def exec_fail(chunk, sd, ed):
        raise RuntimeError("upstream timeout")

    st_err = bf.run_next_batch(executor=exec_fail, max_batches=1)
    assert st_err["status"] == "partial" and st_err["pending_count"] == 15
    assert st_err["last_batch"]["status"] == "failed"

    # Resume with fresh instance from persisted checkpoint!
    bf2 = HeatBackfillStore(tmp_path / "archive")
    st2 = bf2.run_next_batch(executor=exec_ok, max_batches=2)
    assert st2["status"] == "complete" and st2["completed_count"] == 25
    assert st2["pending_count"] == 0
    assert len(calls) == 3

    # Also test route integration with injected executor.
    settings = _settings(tmp_path / "app")
    db = LocalDatabase(
        path=settings.duckdb_path,
        layout=DataLayout.from_root(settings.data_dir),
    )
    db.initialize()
    with db.connect() as conn:
        conn.executemany(
            """INSERT INTO security_master
               (security_id, symbol, exchange, name, list_date, delist_date, status, industry, source, source_batch_id)
               VALUES (?, ?, 'SSE', ?, '2020-01-01', NULL, 'active', '电子', 'akshare', 'b1')""",
            [(f"SSE.{600000 + i:06d}", f"{600000 + i:06d}", f"S{i}") for i in range(15)],
        )
    app = create_app(settings)
    app.state.breadth_backfill_executor = exec_ok
    with TestClient(app) as client:
        assert client.get("/api/v1/market-heat/breadth/backfill").json()["status"] == "idle"
        r1 = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "batch_size": 10},
        ).json()
        assert r1["status"] == "planned" and r1["state"]["total_symbols"] == 15
        r2 = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "batch_size": 10, "execute": True},
        ).json()
        assert r2["status"] == "partial" and r2["state"]["completed_count"] == 10
        r3 = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "batch_size": 10, "execute": True},
        ).json()
        assert r3["status"] == "complete" and r3["state"]["completed_count"] == 15


def test_historical_industry_immutability(tmp_path):
    """P0-1: Changing security_master.industry MUST NOT alter historical industry_breadth."""
    settings = _settings(tmp_path)
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    days = _weekdays(date(2025, 3, 3), 22)
    target = days[-1]

    with db.connect() as conn:
        for idx, d in enumerate(days):
            prev_d = days[idx - 1] if idx > 0 else None
            conn.execute(
                """INSERT INTO trading_calendar
                   (exchange, trade_date, is_open, previous_open_date, session_no, source, source_batch_id)
                   VALUES ('SSE', ?, true, ?, ?, 'akshare', 'b1')""",
                [d, prev_d, idx + 1],
            )
        conn.executemany(
            """INSERT INTO security_master
               (security_id, symbol, exchange, name, list_date, delist_date, status, industry, source, source_batch_id)
               VALUES (?, ?, 'SSE', ?, '2020-01-01', NULL, 'active', ?, 'akshare', 'b1')""",
            [
                ("SSE.600101", "600101", "有历史行业", "电子"),
                ("SSE.600102", "600102", "无历史行业", "银行"),
            ],
        )
        conn.execute(
            """INSERT INTO security_industry_history
               (record_id, security_id, classification_system, industry_code, industry_name,
                effective_from, effective_until, published_at, knowledge_time, history_mode, source, source_batch_id)
               VALUES ('r_pit', 'SSE.600101', 'sw', '270000', '半导体', '2024-01-01', NULL, ?, ?, 'verified_history', 'akshare', 'b1')""",
            [datetime(2024, 1, 1, 9, 0), datetime(2024, 1, 1, 9, 0)],
        )
        rows = []
        for idx, d in enumerate(days):
            c1 = 10.0 if idx < len(days) - 1 else 10.5
            c2 = 10.0 if idx < len(days) - 1 else 9.5
            rows.append(
                ("SSE.600101", d, "qfq", c1, c1, c1, c1, 1000.0, 10000.0, "b1", "published")
            )
            rows.append(
                ("SSE.600102", d, "qfq", c2, c2, c2, c2, 1000.0, 10000.0, "b1", "published")
            )
        conn.executemany(
            """INSERT INTO daily_bar
               (security_id, trade_date, adjustment, open, high, low, close, volume, amount, source_batch_id, quality_status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            rows,
        )

    with TestClient(create_app(settings)) as client:
        before = client.get(f"/api/v1/market-heat/breadth?day={target.isoformat()}&days=7").json()
        ib1 = before["industry_breadth"]
        # Only 600101 has PIT history; 600102 MUST be excluded from historical industry_breadth!
        assert ib1["pit_member_count"] == 1
        assert ib1["excluded_no_pit_count"] == 1
        assert ib1["coverage"] == 50.0
        assert [r["industry"] for r in ib1["rows"]] == ["半导体"]
        assert ib1["up_count"] == 1 and ib1["total_count"] == 1 and ib1["rate"] == 100.0

        # Mutate security_master.industry while keeping historical prices unchanged!
        with db.connect() as conn:
            conn.execute("UPDATE security_master SET industry = '全新变更行业'")

        after = client.get(f"/api/v1/market-heat/breadth?day={target.isoformat()}&days=7").json()
        ib2 = after["industry_breadth"]
        assert ib2 == ib1
        s2 = next(s for s in after["samples"] if s["code"] == "600102")
        assert s2["reference_industry"] == "全新变更行业"
        assert s2["industry_in_history"] is False


def test_backfill_partial_failure_retries_only_failed_symbols(tmp_path):
    """P0-2: 10 symbols, 9 ok + 1 fail -> NOT complete, retry ONLY the 1 failed symbol, clear on success."""
    from ai_quant_assistant.storage.heat_backfill import HeatBackfillStore

    bf = HeatBackfillStore(tmp_path / "bf")
    syms = [f"{600000 + i:06d}" for i in range(10)]
    bf.confirm_plan(symbols=syms, start_date="2025-01-01", end_date="2025-12-31", batch_size=10)

    seen_chunks = []

    def exec_partial(chunk, sd, ed):
        seen_chunks.append(list(chunk))
        if len(seen_chunks) == 1:
            return {"rows_written": 90, "failed": {"600009": "timeout"}}
        return {"rows_written": 10, "failed": {}}

    st1 = bf.run_next_batch(executor=exec_partial, max_batches=1)
    assert st1["status"] == "partial"  # NEVER complete while 600009 failed!
    assert st1["completed_count"] == 9
    assert st1["failed_count"] == 1
    assert st1["failed_symbols"] == ["600009"]
    assert st1["pending_count"] == 1

    # Next run retries ONLY the 1 failed symbol!
    st2 = bf.run_next_batch(executor=exec_partial, max_batches=1, retry_only=True)
    assert seen_chunks[1] == ["600009"]
    assert st2["status"] == "complete"
    assert st2["completed_count"] == 10
    assert st2["failed_count"] == 0
    assert st2["failed_symbols"] == []
    assert st2["pending_count"] == 0


def _fake_calendar(start: date, end: date):
    import pandas as pd

    rows = []
    prev = None
    sess = 1
    cur = start
    while cur <= end:
        if cur.weekday() < 5:
            rows.append(
                {
                    "exchange": "SSE",
                    "trade_date": cur,
                    "is_open": True,
                    "previous_open_date": prev,
                    "next_open_date": None,
                    "session_no": sess,
                    "source": "akshare",
                }
            )
            prev = cur
            sess += 1
        cur += timedelta(days=1)
    return pd.DataFrame(rows)


def _fake_bars(symbol: str, start: date, end: date, adj: str):
    import pandas as pd

    rows = []
    cur = start
    while cur <= end:
        if cur.weekday() < 5:
            rows.append(
                {
                    "security_id": f"SSE.{symbol}" if symbol.startswith("6") else f"SZSE.{symbol}",
                    "trade_date": cur,
                    "adjustment": adj,
                    "open": 10.0,
                    "high": 10.5,
                    "low": 9.8,
                    "close": 10.2,
                    "volume": 1000.0,
                    "amount": 10200.0,
                    "source": "akshare",
                }
            )
        cur += timedelta(days=1)
    return pd.DataFrame(rows)


def test_real_app_backfill_executor_and_partition_failures(tmp_path, monkeypatch):
    """P0-1, P0-2, P1-1: Real create_app() -> build_market_sync_executor -> AkShareProvider -> MarketDataSyncService."""
    from ai_quant_assistant.providers.akshare_provider import AkShareProvider
    from ai_quant_assistant.storage.heat_backfill import (
        HeatBackfillStore,
        build_market_sync_executor,
    )

    init_kwargs = []
    real_init = AkShareProvider.__init__

    def spy_init(self, *args, **kwargs):
        init_kwargs.append(dict(kwargs))
        return real_init(self, *args, **kwargs)

    fail_set: set[tuple[str, str, int]] = set()
    fail_calendar = False

    def mock_cal(self):
        if fail_calendar:
            raise RuntimeError("calendar upstream down")
        return _fake_calendar(date(2025, 12, 29), date(2026, 1, 5))

    def mock_bars(self, symbol, start_date, end_date, adjustment="qfq"):
        if (symbol, adjustment, start_date.year) in fail_set:
            raise RuntimeError(f"boom {symbol} {adjustment} {start_date.year}")
        return _fake_bars(symbol, start_date, end_date, adjustment)

    monkeypatch.setattr(AkShareProvider, "__init__", spy_init)
    monkeypatch.setattr(AkShareProvider, "get_trading_calendar", mock_cal)
    monkeypatch.setattr(AkShareProvider, "get_daily_bars", mock_bars)

    # 1) Real app initialization path + P1-1 batch_size mismatch rejected with 409!
    settings = _settings(tmp_path / "app")
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    syms10 = [f"{600000 + i:06d}" for i in range(10)]
    with db.connect() as conn:
        conn.executemany(
            """INSERT INTO security_master
               (security_id, symbol, exchange, name, list_date, delist_date, status, industry, source, source_batch_id)
               VALUES (?, ?, 'SSE', ?, '2020-01-01', NULL, 'active', '电子', 'akshare', 'b1')""",
            [(f"SSE.{s}", s, f"S{s}") for s in syms10],
        )

    app = create_app(settings)
    assert app.state.settings.cache_dir == settings.cache_dir
    with TestClient(app) as client:
        plan_res = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={
                "confirm": True,
                "batch_size": 50,
                "start_date": "2025-12-29",
                "end_date": "2026-01-05",
            },
        )
        assert plan_res.status_code == 200
        # Modifying batch_size from 50 to 10 without re-confirming MUST return 409!
        mismatch = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "batch_size": 10, "execute": True, "allow_network": True},
        )
        assert mismatch.status_code == 409

        # Confirm with batch_size=10 and fail 1 qfq partition (plus another cross-year qfq for same stock!).
        client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={
                "confirm": True,
                "batch_size": 10,
                "start_date": "2025-12-29",
                "end_date": "2026-01-05",
            },
        )
        fail_set.add(("600009", "qfq", 2026))
        r_one = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "batch_size": 10, "execute": True, "allow_network": True},
        )
        assert r_one.status_code == 200
        st1 = r_one.json()["state"]
        # Real AkShareProvider initialized with required cache_dir, retries, timeout_seconds!
        assert init_kwargs and init_kwargs[-1]["cache_dir"] is not None
        assert init_kwargs[-1]["retries"] == settings.akshare_retries
        assert init_kwargs[-1]["timeout_seconds"] == settings.akshare_timeout_seconds
        assert st1["status"] == "partial"
        assert st1["completed_count"] == 9 and st1["failed_count"] == 1
        assert st1["failed_symbols"] == ["600009"]
        assert any("SSE.600009:qfq:2026" in k for k in st1["failed_partitions"])

        # Clear failure and retry ONLY 600009 -> MUST clear failed_symbols & failed_partitions -> complete!
        fail_set.clear()
        r_retry = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={
                "confirm": True,
                "batch_size": 10,
                "execute": True,
                "allow_network": True,
                "retry_only": True,
            },
        ).json()["state"]
        assert r_retry["status"] == "complete"
        assert r_retry["completed_count"] == 10
        assert r_retry["failed_count"] == 0
        assert r_retry["failed_partition_count"] == 0

    def _fresh_db(name: str, syms: list[str]) -> LocalDatabase:
        s = _settings(tmp_path / name)
        d = LocalDatabase(path=s.duckdb_path, layout=DataLayout.from_root(s.data_dir))
        d.initialize()
        with d.connect() as conn:
            conn.executemany(
                """INSERT INTO security_master
                   (security_id, symbol, exchange, name, list_date, delist_date, status, industry, source, source_batch_id)
                   VALUES (?, ?, 'SSE', ?, '2020-01-01', NULL, 'active', '电子', 'akshare', 'b1')""",
                [(f"SSE.{sym}", sym, f"S{sym}") for sym in syms],
            )
        return d

    # 2) Same stock fails across multiple partitions (cross-year + none/qfq).
    db_multi = _fresh_db("db_multi", syms10)
    bf_multi = HeatBackfillStore(tmp_path / "bf_multi")
    bf_multi.confirm_plan(
        symbols=syms10, start_date="2025-12-29", end_date="2026-01-05", batch_size=10
    )
    fail_set.update({("600003", "none", 2025), ("600003", "qfq", 2026)})
    exec_multi = build_market_sync_executor(db_multi, settings=settings, cache_dir=tmp_path / "c2")
    st_m = bf_multi.run_next_batch(executor=exec_multi, max_batches=1)
    assert st_m["status"] == "partial"
    assert st_m["failed_symbols"] == ["600003"]
    assert st_m["failed_partition_count"] == 2

    # 3) >20 partitions fail (12 stocks x 2 years = 24 failed qfq partitions — NO truncation!).
    syms12 = [f"{600100 + i:06d}" for i in range(12)]
    db24 = _fresh_db("db24", syms12)
    fail_set.clear()
    for s in syms12:
        fail_set.add((s, "qfq", 2025))
        fail_set.add((s, "qfq", 2026))
    bf24 = HeatBackfillStore(tmp_path / "bf24")
    bf24.confirm_plan(symbols=syms12, start_date="2025-12-29", end_date="2026-01-05", batch_size=12)
    exec24 = build_market_sync_executor(db24, settings=settings, cache_dir=tmp_path / "c3")
    st24 = bf24.run_next_batch(executor=exec24, max_batches=1)
    assert st24["status"] == "failed"
    assert st24["failed_count"] == 12
    assert st24["failed_partition_count"] == 24  # Strictly ALL 24 retained, NOT truncated to 20!

    # 4) Whole-batch failure (calendar raises) -> ALL symbols failed!
    fail_set.clear()
    fail_calendar = True
    db_all = _fresh_db("db_all", syms10)
    bf_all = HeatBackfillStore(tmp_path / "bf_all")
    bf_all.confirm_plan(
        symbols=syms10, start_date="2025-12-29", end_date="2026-01-05", batch_size=10
    )
    exec_all = build_market_sync_executor(db_all, settings=settings, cache_dir=tmp_path / "c4")
    st_all = bf_all.run_next_batch(executor=exec_all, max_batches=1)
    assert st_all["status"] == "failed"
    assert st_all["failed_count"] == 10
    assert st_all["completed_count"] == 0
