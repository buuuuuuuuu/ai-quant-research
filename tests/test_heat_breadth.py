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
    # Failed batch moves to independent retry queue; unattempted 5 symbols stay in pending.
    assert st_err["status"] == "partial" and st_err["pending_count"] == 5
    assert st_err["failed_count"] == 10 and st_err["retry_batches"] == 1
    assert st_err["last_batch"]["status"] == "failed"

    # Resume with fresh instance from persisted checkpoint: pending [20..24] runs BEFORE failed [10..19].
    bf2 = HeatBackfillStore(tmp_path / "archive")
    st2 = bf2.run_next_batch(executor=exec_ok, max_batches=2)
    assert st2["status"] == "complete" and st2["completed_count"] == 25
    assert st2["pending_count"] == 0 and st2["failed_count"] == 0
    assert len(calls) == 3
    assert calls[1] == symbols[20:25]
    assert calls[2] == symbols[10:20]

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
        assert (
            r3["status"] == "partial"
            and r3["queue_done"] is True
            and r3["all_covered"] is False
            and r3["uncovered_security_count"] == 15
            and r3["state"]["completed_count"] == 15
        )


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
    assert st1["pending_count"] == 0
    assert st1["retry_batches"] == 1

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
        assert r_retry["status"] == "partial"
        assert r_retry["queue_done"] is True
        assert r_retry["all_covered"] is False
        assert r_retry["completed_count"] == 10
        assert r_retry["failed_count"] == 0
        assert r_retry["failed_partition_count"] == 0
        assert r_retry["symbol_retry_counts"] == {}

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


def test_backfill_queue_separation_30_symbols_batch_12(tmp_path):
    """Round-5 #1: 30 symbols, batch_size=12; if batch 1 (12) all fail, batch 2 MUST run next 12."""
    from ai_quant_assistant.storage.heat_backfill import HeatBackfillStore

    bf = HeatBackfillStore(tmp_path / "bf30")
    syms = [f"{600000 + i:06d}" for i in range(30)]
    st0 = bf.confirm_plan(
        symbols=syms, start_date="2025-01-01", end_date="2025-12-31", batch_size=12
    )
    assert st0["status"] == "planned" and st0["remaining_batches"] == 3

    calls: list[list[str]] = []

    def exec_first_batch_fails(chunk, sd, ed):
        calls.append(list(chunk))
        if len(calls) == 1:
            return {
                "rows_written": 0,
                "failed": {s: "upstream 502" for s in chunk},
                "failed_partitions": {
                    f"{s}:qfq:2025": {"symbol": s, "status": "failed", "error": "upstream 502"}
                    for s in chunk
                },
            }
        return {"rows_written": len(chunk) * 20, "failed": {}, "failed_partitions": {}}

    st1 = bf.run_next_batch(executor=exec_first_batch_fails, max_batches=1)
    assert calls[0] == syms[0:12]
    assert st1["status"] == "failed"
    assert st1["failed_count"] == 12 and st1["retry_batches"] == 1
    assert st1["pending_count"] == 18 and st1["remaining_batches"] == 2

    # Batch 2 MUST advance to syms[12:24], NOT get stuck retrying syms[0:12]!
    st2 = bf.run_next_batch(executor=exec_first_batch_fails, max_batches=1)
    assert calls[1] == syms[12:24]
    assert st2["status"] == "partial"
    assert st2["completed_count"] == 12
    assert st2["pending_count"] == 6 and st2["remaining_batches"] == 1
    assert st2["failed_count"] == 12 and st2["retry_batches"] == 1

    # Batch 3 drains remaining unattempted syms[24:30].
    st3 = bf.run_next_batch(executor=exec_first_batch_fails, max_batches=1)
    assert calls[2] == syms[24:30]
    assert st3["completed_count"] == 18
    assert st3["pending_count"] == 0 and st3["failed_count"] == 12

    # Retry queue independently retries syms[0:12] -> complete!
    st4 = bf.run_next_batch(executor=exec_first_batch_fails, max_batches=1, retry_only=True)
    assert calls[3] == syms[0:12]
    assert st4["status"] == "complete"
    assert st4["completed_count"] == 30
    assert st4["failed_count"] == 0 and st4["failed_partition_count"] == 0


def test_backfill_plan_per_security_coverage_and_resync_mode(tmp_path):
    """Round-5 #2: Market having 252 dates must NOT mark all symbols covered when only 1 has 252 bars."""
    settings = _settings(tmp_path / "cov")
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    days = _weekdays(date(2025, 1, 2), 252)
    target = days[-1]
    syms = [f"{600000 + i:06d}" for i in range(5)]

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
               VALUES (?, ?, 'SSE', ?, '2020-01-01', NULL, 'active', '电子', 'akshare', 'b1')""",
            [(f"SSE.{s}", s, f"S{s}") for s in syms],
        )
        # Only 600000 has all 252 valid qfq bars; 600001..600004 only have 100 bars!
        rows = []
        for idx, d in enumerate(days):
            rows.append(
                ("SSE.600000", d, "qfq", 10.0, 10.2, 9.8, 10.1, 1000.0, 10000.0, "b1", "published")
            )
            if idx >= 152:
                for s in syms[1:]:
                    rows.append(
                        (
                            f"SSE.{s}",
                            d,
                            "qfq",
                            10.0,
                            10.2,
                            9.8,
                            10.1,
                            1000.0,
                            10000.0,
                            "b1",
                            "published",
                        )
                    )
        conn.executemany(
            """INSERT INTO daily_bar
               (security_id, trade_date, adjustment, open, high, low, close, volume, amount, source_batch_id, quality_status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            rows,
        )

    exec_calls: list[list[str]] = []

    def spy_exec(chunk, sd, ed):
        exec_calls.append(list(chunk))
        return {"rows_written": len(chunk) * 10, "failed": {}, "failed_partitions": {}}

    app = create_app(settings)
    app.state.breadth_backfill_executor = spy_exec
    with TestClient(app) as client:
        # GET breadth plan sees 252 market dates BUT only 1/5 symbols covered!
        g = client.get(f"/api/v1/market-heat/breadth?day={target.isoformat()}&days=30").json()
        p = g["backfill_plan"]
        assert p["available_days"] == 252
        assert p["security_count"] == 5
        assert p["covered_security_count"] == 1
        assert p["uncovered_security_count"] == 4
        assert p["status"] == "ready" and p["can_execute"] is True

        # Incremental confirm selects ONLY the 4 uncovered symbols!
        r_inc = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "batch_size": 10, "mode": "incremental"},
        ).json()
        assert r_inc["status"] == "planned"
        assert r_inc["state"]["total_symbols"] == 4
        assert r_inc["state"]["mode"] == "incremental"

        # Now finish seeding the remaining 152 days for syms[1:] so ALL 5 have 252 valid qfq bars.
        with db.connect() as conn:
            extra = [
                (f"SSE.{s}", d, "qfq", 10.0, 10.2, 9.8, 10.1, 1000.0, 10000.0, "b2", "published")
                for d in days[:152]
                for s in syms[1:]
            ]
            conn.executemany(
                """INSERT INTO daily_bar
                   (security_id, trade_date, adjustment, open, high, low, close, volume, amount, source_batch_id, quality_status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                extra,
            )

        # Fresh plan says complete, can_execute=False!
        g2 = client.get(f"/api/v1/market-heat/breadth?day={target.isoformat()}&days=30").json()
        assert g2["backfill_plan"]["status"] == "complete"
        assert g2["backfill_plan"]["can_execute"] is False
        assert g2["backfill_plan"]["uncovered_security_count"] == 0

        # Trying incremental confirm/execute when already complete MUST NOT download all stocks!
        r_noop = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "batch_size": 10, "mode": "incremental"},
        ).json()
        assert r_noop["status"] == "complete" and r_noop["executed"] is False
        assert exec_calls == []

        # Fresh app state (clear old pending checkpoint) -> incremental execute refuses download!
        from ai_quant_assistant.storage.heat_backfill import HeatBackfillStore

        (settings.cache_dir / "market-archive-v1" / "backfill_state.json").unlink(missing_ok=True)
        r_exec_noop = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "batch_size": 10, "mode": "incremental", "execute": True},
        )
        # MARKET-HEAT-10B P0-2 strictly forbids execute=True without a confirmed checkpoint.
        assert r_exec_noop.status_code == 409
        assert "尚未确认" in r_exec_noop.json()["detail"]
        assert exec_calls == []
        assert (
            HeatBackfillStore(settings.cache_dir / "market-archive-v1").read()["status"] == "idle"
        )

        # Explicit mode="resync" selects ALL 5 symbols; mode mismatch returns HTTP 409!
        r_rs = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "batch_size": 10, "mode": "resync"},
        ).json()
        assert r_rs["status"] == "planned"
        assert r_rs["state"]["mode"] == "resync" and r_rs["state"]["total_symbols"] == 5

        mismatch = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "batch_size": 10, "mode": "incremental", "execute": True},
        )
        assert mismatch.status_code == 409

        r_rs_run = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "batch_size": 10, "mode": "resync", "execute": True},
        ).json()
        assert r_rs_run["executed"] is True and r_rs_run["status"] == "complete"
        assert exec_calls == [syms]


def test_backfill_db_error_preserves_checkpoint_and_never_complete(tmp_path):
    """Round-5 #3: DB/security_master errors or empty universe MUST fail loudly and keep checkpoint."""
    from ai_quant_assistant.storage.heat_backfill import HeatBackfillStore

    settings = _settings(tmp_path / "dberr")
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()

    # Seed valid initial checkpoint to prove errors NEVER overwrite it.
    bf = HeatBackfillStore(settings.cache_dir / "market-archive-v1")
    bf.confirm_plan(
        symbols=[f"{600000 + i:06d}" for i in range(10)],
        start_date="2025-01-01",
        end_date="2025-12-31",
        batch_size=10,
    )
    called = []

    def spy_exec(chunk, sd, ed):
        called.append(list(chunk))
        return {"rows_written": 0, "failed": {}, "failed_partitions": {}}

    app = create_app(settings)
    app.state.breadth_backfill_executor = spy_exec
    with TestClient(app) as client:
        # Case A: security_master is empty (0 rows) -> HTTP 409, checkpoint untouched, no download.
        r_empty = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "batch_size": 10, "execute": True, "allow_network": True},
        )
        assert r_empty.status_code == 409
        assert called == []
        assert bf.read()["status"] == "planned" and bf.read()["total_symbols"] == 10

        # Case B: security_master query fails (table missing/broken) -> HTTP 503, checkpoint untouched!
        with db.connect() as conn:
            conn.execute("DROP VIEW IF EXISTS published_daily_bar")
        r_err = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "batch_size": 10, "execute": True, "allow_network": True},
        )
        assert r_err.status_code == 503
        assert "未覆盖已有补齐计划" in r_err.json()["detail"]
        assert called == []
        st_after = bf.read()
        assert st_after["status"] == "planned"
        assert st_after["total_symbols"] == 10
        assert st_after["pending_count"] == 10

        # Case C: database unavailable (missing path) -> HTTP 503, checkpoint untouched!
        app.state.database = None
        r_nodb = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "batch_size": 10, "execute": True, "allow_network": True},
        )
        assert r_nodb.status_code == 503
        assert called == []
        assert bf.read()["status"] == "planned" and bf.read()["total_symbols"] == 10

    # Also verify HeatBackfillStore.confirm_plan refuses empty symbols directly.
    import pytest

    with pytest.raises(ValueError, match="证券范围为空"):
        bf.confirm_plan(symbols=[], start_date="2025-01-01", end_date="2025-12-31", batch_size=10)


def test_backfill_stale_bars_do_not_mask_recent_gap(tmp_path):
    """Round-6 P1-1: Stale bars outside target 252-day window must NOT offset recent gaps."""
    settings = _settings(tmp_path / "stale")
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    old_days = _weekdays(date(2022, 1, 3), 252)
    recent_days = _weekdays(date(2025, 11, 3), 280)
    # Cap calendar before today so test is deterministic.
    target_window = recent_days[-252:]
    win_start = target_window[0].isoformat()
    win_end = target_window[-1].isoformat()

    with db.connect() as conn:
        all_cal = old_days + recent_days
        for idx, d in enumerate(all_cal):
            prev_d = all_cal[idx - 1] if idx > 0 else None
            conn.execute(
                """INSERT INTO trading_calendar
                   (exchange, trade_date, is_open, previous_open_date, session_no, source, source_batch_id)
                   VALUES ('SSE', ?, true, ?, ?, 'akshare', 'b1')""",
                [d, prev_d, idx + 1],
            )
        conn.executemany(
            """INSERT INTO security_master
               (security_id, symbol, exchange, name, list_date, delist_date, status, industry, source, source_batch_id)
               VALUES (?, ?, 'SSE', ?, '2020-01-01', NULL, 'active', '电子', 'akshare', 'b1')""",
            [
                ("SSE.600001", "600001", "近期完整"),
                ("SSE.600002", "600002", "仅过期行情"),
            ],
        )
        rows = [
            ("SSE.600001", d, "qfq", 10.0, 10.2, 9.8, 10.1, 1000.0, 10000.0, "b1", "published")
            for d in target_window
        ] + [
            ("SSE.600002", d, "qfq", 10.0, 10.2, 9.8, 10.1, 1000.0, 10000.0, "b0", "published")
            for d in old_days
        ]
        conn.executemany(
            """INSERT INTO daily_bar
               (security_id, trade_date, adjustment, open, high, low, close, volume, amount, source_batch_id, quality_status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            rows,
        )

    exec_calls: list[tuple[list[str], str, str]] = []

    def spy_exec(chunk, sd, ed):
        exec_calls.append((list(chunk), sd, ed))
        return {"rows_written": len(chunk) * 10, "failed": {}, "failed_partitions": {}}

    app = create_app(settings)
    app.state.breadth_backfill_executor = spy_exec
    with TestClient(app) as client:
        # 1) GET preview (no day param) anchors on latest calendar open day and flags stale 600002.
        g = client.get("/api/v1/market-heat/breadth?days=30").json()
        p = g["backfill_plan"]
        assert p["window_start"] == win_start
        assert p["window_end"] == win_end
        assert p["available_days"] == 252
        assert p["covered_security_count"] == 1
        assert p["uncovered_security_count"] == 1
        assert p["status"] == "ready" and p["can_execute"] is True

        # 2) POST confirm (even without explicit dates) matches preview window and selects ONLY 600002!
        r_plan = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "batch_size": 10, "mode": "incremental"},
        ).json()
        assert r_plan["status"] == "planned"
        assert r_plan["plan"]["window_start"] == win_start
        assert r_plan["plan"]["window_end"] == win_end
        assert r_plan["state"]["start_date"] == win_start
        assert r_plan["state"]["end_date"] == win_end
        assert r_plan["state"]["total_symbols"] == 1

        # 3) Explicit wider range (2022..win_end) MUST STILL NOT let 2022 bars satisfy latest 252d window!
        r_wide = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={
                "confirm": True,
                "batch_size": 10,
                "mode": "incremental",
                "start_date": "2022-01-03",
                "end_date": win_end,
            },
        ).json()
        assert r_wide["plan"]["uncovered_security_count"] == 1
        assert r_wide["state"]["total_symbols"] == 1

        # 4) Execute runs ONLY 600002 on that exact window.
        r_run = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "batch_size": 10, "mode": "incremental", "execute": True},
        ).json()
        assert r_run["executed"] is True
        assert exec_calls == [(["600002"], "2022-01-03", win_end)]


def test_backfill_incremental_reconciles_external_completion(tmp_path):
    """Round-6 P1-2: Symbols completed by another task after confirm must NOT be re-downloaded."""
    settings = _settings(tmp_path / "reconcile")
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    days = _weekdays(date(2025, 1, 2), 252)
    win_start = days[0].isoformat()
    win_end = days[-1].isoformat()
    syms = ["600001", "600002", "600003", "600004"]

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
               VALUES (?, ?, 'SSE', ?, '2020-01-01', NULL, 'active', '电子', 'akshare', 'b1')""",
            [(f"SSE.{s}", s, f"S{s}") for s in syms],
        )
        # Only 600001 covered initially; 600002/600003/600004 missing.
        conn.executemany(
            """INSERT INTO daily_bar
               (security_id, trade_date, adjustment, open, high, low, close, volume, amount, source_batch_id, quality_status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                ("SSE.600001", d, "qfq", 10.0, 10.2, 9.8, 10.1, 1000.0, 10000.0, "b1", "published")
                for d in days
            ],
        )

    exec_calls: list[list[str]] = []

    def spy_exec(chunk, sd, ed):
        exec_calls.append(list(chunk))
        return {"rows_written": len(chunk) * 10, "failed": {}, "failed_partitions": {}}

    app = create_app(settings)
    app.state.breadth_backfill_executor = spy_exec
    with TestClient(app) as client:
        # Confirm plan -> pending = [600002, 600003, 600004].
        r_plan = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={
                "confirm": True,
                "batch_size": 10,
                "mode": "incremental",
                "start_date": win_start,
                "end_date": win_end,
            },
        ).json()
        assert r_plan["state"]["pending_count"] == 3

        # Another task completes 600002 and 600003 externally!
        with db.connect() as conn:
            conn.executemany(
                """INSERT INTO daily_bar
                   (security_id, trade_date, adjustment, open, high, low, close, volume, amount, source_batch_id, quality_status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        f"SSE.{s}",
                        d,
                        "qfq",
                        10.0,
                        10.2,
                        9.8,
                        10.1,
                        1000.0,
                        10000.0,
                        "ext",
                        "published",
                    )
                    for s in ("600002", "600003")
                    for d in days
                ],
            )

        # Execute -> MUST skip 600002 and 600003 and download ONLY 600004!
        r_run = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "batch_size": 10, "mode": "incremental", "execute": True},
        ).json()
        assert r_run["executed"] is True
        assert r_run["skipped_covered_count"] == 2
        assert exec_calls == [["600004"]]
        assert r_run["state"]["status"] == "partial"
        assert r_run["state"]["queue_done"] is True
        assert r_run["state"]["all_covered"] is False
        assert r_run["state"]["uncovered_security_count"] == 1

        # Scenario B: Confirm a fresh checkpoint on 600004, then fill 600004 externally too.
        exec_calls.clear()
        r_plan2 = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={
                "confirm": True,
                "batch_size": 10,
                "mode": "incremental",
                "start_date": win_start,
                "end_date": win_end,
            },
        ).json()
        assert r_plan2["state"]["pending_count"] == 1
        with db.connect() as conn:
            conn.executemany(
                """INSERT INTO daily_bar
                   (security_id, trade_date, adjustment, open, high, low, close, volume, amount, source_batch_id, quality_status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        "SSE.600004",
                        d,
                        "qfq",
                        10.0,
                        10.2,
                        9.8,
                        10.1,
                        1000.0,
                        10000.0,
                        "ext2",
                        "published",
                    )
                    for d in days
                ],
            )

        # Execute -> ALL covered now -> executed=False, executor NOT called!
        r_noop = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "batch_size": 10, "mode": "incremental", "execute": True},
        ).json()
        assert r_noop["executed"] is False
        assert r_noop["status"] == "complete"
        assert r_noop["skipped_covered_count"] == 1
        assert r_noop["state"]["pending_count"] == 0
        assert r_noop["state"]["status"] == "complete"
        assert exec_calls == []


def test_backfill_resync_refetches_and_counts_new_rows(tmp_path, monkeypatch):
    """Round-6 P1-3: Repeated resync with identical params must create new batches and re-fetch."""
    from ai_quant_assistant.providers.akshare_provider import AkShareProvider
    from ai_quant_assistant.storage.heat_backfill import build_market_sync_executor

    settings = _settings(tmp_path / "resync")
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    syms = ["600001", "600002"]
    with db.connect() as conn:
        conn.executemany(
            """INSERT INTO security_master
               (security_id, symbol, exchange, name, list_date, delist_date, status, industry, source, source_batch_id)
               VALUES (?, ?, 'SSE', ?, '2020-01-01', NULL, 'active', '电子', 'akshare', 'b1')""",
            [(f"SSE.{s}", s, f"S{s}") for s in syms],
        )

    bar_calls: list[tuple[str, str, int]] = []

    def mock_cal(self):
        return _fake_calendar(date(2025, 12, 29), date(2026, 1, 5))

    def mock_bars(self, symbol, start_date, end_date, adjustment="qfq"):
        bar_calls.append((symbol, adjustment, start_date.year))
        return _fake_bars(symbol, start_date, end_date, adjustment)

    monkeypatch.setattr(AkShareProvider, "get_trading_calendar", mock_cal)
    monkeypatch.setattr(AkShareProvider, "get_daily_bars", mock_bars)

    inc_exec = build_market_sync_executor(
        db, settings=settings, cache_dir=tmp_path / "c_inc", mode="incremental"
    )
    resync_exec = build_market_sync_executor(
        db, settings=settings, cache_dir=tmp_path / "c_rs", mode="resync"
    )

    # 1) First incremental run fetches all partitions (2 syms x 2 adjs x 2 years = 8 calls).
    out1 = inc_exec(syms, "2025-12-29", "2026-01-05")
    assert out1["resumed"] is False and out1["rows_written"] > 0
    assert len(bar_calls) == 8

    # 2) Repeat incremental with identical params -> preserves resume=True, 0 fetches, 0 NEW rows!
    bar_calls.clear()
    out2 = inc_exec(syms, "2025-12-29", "2026-01-05")
    assert out2["resumed"] is True
    assert out2["batch_id"] == out1["batch_id"]
    assert out2["rows_written"] == 0
    assert bar_calls == []

    # 3) First resync with identical params -> brand-new batch, re-fetches all 8 partitions!
    bar_calls.clear()
    out3 = resync_exec(syms, "2025-12-29", "2026-01-05")
    assert out3["resumed"] is False
    assert out3["batch_id"] != out1["batch_id"]
    assert out3["rows_written"] == out1["rows_written"]
    assert len(bar_calls) == 8

    # 4) Second resync with identical params -> STILL brand-new batch and re-fetches all 8!
    bar_calls.clear()
    out4 = resync_exec(syms, "2025-12-29", "2026-01-05")
    assert out4["resumed"] is False
    assert out4["batch_id"] != out3["batch_id"]
    assert out4["rows_written"] == out1["rows_written"]
    assert len(bar_calls) == 8


def test_backfill_cross_date_param_mismatch_returns_409_and_inherits_omitted(tmp_path):
    """Round-7 P1: Cross-date/param mismatch on execute or retry_only MUST return 409 without mutating checkpoint or calling network."""
    from ai_quant_assistant.storage.heat_backfill import HeatBackfillStore

    settings = _settings(tmp_path / "r7_xdate")
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    days = _weekdays(date(2025, 1, 2), 252)
    win_start = days[0].isoformat()
    win_end = days[-1].isoformat()
    syms = [f"{600000 + i:06d}" for i in range(12)]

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
               VALUES (?, ?, 'SSE', ?, '2020-01-01', NULL, 'active', '电子', 'akshare', 'b1')""",
            [(f"SSE.{s}", s, f"S{s}") for s in syms],
        )

    calls: list[tuple[list[str], str, str]] = []
    fail_first = True

    def spy_exec(chunk, sd, ed):
        calls.append((list(chunk), sd, ed))
        if fail_first:
            return {
                "rows_written": 0,
                "failed": {chunk[0]: "boom"},
                "failed_partitions": {
                    f"{chunk[0]}:qfq:2025": {
                        "symbol": chunk[0],
                        "status": "failed",
                        "error": "boom",
                    }
                },
            }
        return {"rows_written": len(chunk) * 5, "failed": {}, "failed_partitions": {}}

    bf = HeatBackfillStore(settings.cache_dir / "market-archive-v1")
    app = create_app(settings)
    app.state.breadth_backfill_executor = spy_exec

    with TestClient(app) as client:
        # Confirm incremental plan (batch_size=10, target_days=252, win_start..win_end).
        r_plan = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={
                "confirm": True,
                "mode": "incremental",
                "batch_size": 10,
                "target_days": 252,
                "start_date": win_start,
                "end_date": win_end,
            },
        )
        assert r_plan.status_code == 200
        snap_before = bf.read()

        # Any mismatch on execute=True MUST return 409, leave checkpoint intact, zero calls!
        bad_payloads = [
            {"confirm": True, "execute": True, "start_date": "2024-06-01"},
            {"confirm": True, "execute": True, "end_date": "2025-11-01"},
            {"confirm": True, "execute": True, "target_days": 120},
            {"confirm": True, "execute": True, "mode": "resync"},
            {"confirm": True, "execute": True, "batch_size": 20},
        ]
        for p in bad_payloads:
            resp = client.post("/api/v1/market-heat/breadth/backfill", json=p)
            assert resp.status_code == 409, p
            assert calls == []
            assert bf.read() == snap_before

        # Omitting all optional params inherits confirmed plan cleanly (batch 1: 10 syms, 1 fails).
        r_run = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "execute": True},
        )
        assert r_run.status_code == 200 and r_run.json()["executed"] is True
        assert calls[0] == (syms[:10], win_start, win_end)
        snap_after_fail = bf.read()
        assert snap_after_fail["failed_count"] == 1
        assert snap_after_fail["pending_count"] == 2

        # Cross-date / param mismatch on retry_only=True MUST also return 409 without mutating checkpoint or calling executor!
        calls.clear()
        for p in bad_payloads:
            retry_p = {**p, "retry_only": True}
            resp = client.post("/api/v1/market-heat/breadth/backfill", json=retry_p)
            assert resp.status_code == 409, retry_p
            assert calls == []
            assert bf.read() == snap_after_fail

        # Retrying with omitted params inherits confirmed plan and retries ONLY the failed symbol on win_start..win_end.
        fail_first = False
        r_retry = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "execute": True, "retry_only": True},
        )
        assert r_retry.status_code == 200
        assert calls == [([syms[0]], win_start, win_end)]
        assert bf.read()["failed_count"] == 0

        # Confirm resync plan and verify cross-date mismatch returns 409 while omitted params inherit resync!
        calls.clear()
        r_rs = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={
                "confirm": True,
                "mode": "resync",
                "batch_size": 12,
                "target_days": 252,
                "start_date": win_start,
                "end_date": win_end,
            },
        )
        assert r_rs.status_code == 200
        snap_rs = bf.read()
        assert snap_rs["mode"] == "resync"

        resp_rs_bad = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "execute": True, "end_date": "2025-10-10"},
        )
        assert resp_rs_bad.status_code == 409
        assert calls == []
        assert bf.read() == snap_rs

        r_rs_run = client.post(
            "/api/v1/market-heat/breadth/backfill",
            json={"confirm": True, "execute": True},
        )
        assert r_rs_run.status_code == 200 and r_rs_run.json()["state"]["mode"] == "resync"
        assert calls == [(syms, win_start, win_end)]


def test_breadth_coverage_thresholds_and_lagging_benchmark(tmp_path):
    """MARKET-HEAT-10A P0-1 & P1-8: <70% shows 样本不足, 70-90% shows 覆盖不足, lagging CSI300 reports date."""
    from datetime import date, timedelta

    from ai_quant_assistant.research.heat_breadth import (
        classify_breadth_coverage,
        compute_breadth,
        compute_breadth_from_duckdb,
    )
    from ai_quant_assistant.storage.database import LocalDatabase
    from ai_quant_assistant.storage.layout import DataLayout

    assert classify_breadth_coverage(26.0, 13, 50)["status"] == "insufficient_sample"
    assert classify_breadth_coverage(26.0, 13, 50)["label"] == "样本不足"
    assert classify_breadth_coverage(70.0, 7, 10)["status"] == "low_coverage"
    assert classify_breadth_coverage(89.9, 899, 1000)["label"] == "覆盖不足"
    assert classify_breadth_coverage(90.0, 9, 10)["status"] == "ok"

    # Fixed sample: 13 trading stocks with 25-day history + 37 missing-quote stocks -> 13/50 = 26% (<70%)
    uni = [
        dict(code=f"{i:06d}", name=f"S{i}", change=1.0, trade_status="trading")
        for i in range(13)
    ] + [
        dict(code=f"{i:06d}", name=f"S{i}", change=None, trade_status="trading")
        for i in range(13, 50)
    ]
    closes = {f"{i:06d}": [10.0 + d * 0.1 for d in range(25)] for i in range(13)}
    res = compute_breadth("2026-12-23", uni, closes, benchmark_change=-0.5)
    assert res["ma20"]["rate"] == 100.0
    assert res["ma20"]["denominator"] == 13
    assert res["coverage"] == 26.0
    assert res["coverage_status"] == "insufficient_sample"
    assert res["coverage_label"] == "样本不足"
    assert "不可代表全市场广度" in res["coverage_note"]

    # Real DuckDB: benchmark lags 1 trading day (ends 1 day before selected) and coverage < 70%
    settings = _settings(tmp_path)
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    days = []
    cur = date(2026, 11, 1)
    while len(days) < 25:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    selected = days[-1].isoformat()
    lag_day = days[-2].isoformat()
    with db.connect() as conn:
        for idx, d in enumerate(days):
            prev_d = days[idx - 1] if idx > 0 else None
            conn.execute(
                """INSERT INTO trading_calendar (exchange, trade_date, is_open, previous_open_date, session_no, source, source_batch_id)
                   VALUES ('SSE', ?, TRUE, ?, ?, 'akshare:test', 'b-0')""",
                [d, prev_d, idx + 1],
            )
        conn.execute(
            """INSERT INTO benchmark_master (benchmark_id, symbol, name, source, source_batch_id)
               VALUES ('INDEX.csi000300', 'csi000300', '沪深300', 'test', 'b-0')"""
        )
        for d in days[:-1]:
            conn.execute(
                """INSERT INTO benchmark_daily_bar
                   (benchmark_id, trade_date, close, source, source_batch_id, quality_status)
                   VALUES ('INDEX.csi000300', ?, 4010.0, 'test', 'b-0', 'published')""",
                [d],
            )
        for i in range(10):
            sid = f"SSE.{600000 + i:06d}"
            conn.execute(
                """INSERT INTO security_master (security_id, exchange, symbol, name, list_date, status, source, source_batch_id)
                   VALUES (?, 'SSE', ?, ?, DATE '2020-01-01', 'active', 'test', 'b-0')""",
                [sid, f"{600000 + i:06d}", f"股{i}"],
            )
            if i < 2:  # Only 2/10 = 20% have bars!
                for k, d in enumerate(days):
                    px = 10.0 + k * 0.2
                    conn.execute(
                        """INSERT INTO daily_bar
                           (security_id, trade_date, adjustment, open, high, low, close, volume, amount, source_batch_id, quality_status)
                           VALUES (?, ?, 'qfq', ?, ?, ?, ?, 1000, 10000, 'b-0', 'published')""",
                        [sid, d, px, px, px, px],
                    )

    with db.connect(read_only=True) as conn:
        _, cur_b = compute_breadth_from_duckdb(
            conn,
            selected,
            days[0].isoformat(),
            days[0].isoformat(),
            calendar_days=[d.isoformat() for d in days],
            calendar_verified=True,
        )
    assert cur_b["coverage_status"] == "insufficient_sample"
    assert cur_b["ma20"]["denominator"] == 2
    assert cur_b["target_count"] == 10
    assert cur_b["benchmark_status"] == "lagging"
    assert cur_b["benchmark_latest_date"] == lag_day
    assert lag_day in cur_b["benchmark_note"]

    with TestClient(create_app(settings)) as client:
        s = client.get(f"/api/v1/market-heat/summary?day={selected}").json()
        assert s["breadth"]["status"] == "insufficient_sample"
        assert s["breadth"]["coverage"] == 20.0
        assert s["breadth"]["ma20_den"] == 2 and s["breadth"]["target_count"] == 10

    # Review #3: Unrounded ratio thresholds (69.96% rounds to 70.0% but MUST stay insufficient_sample;
    # 89.96% rounds to 90.0% but MUST stay low_coverage).
    c6996 = classify_breadth_coverage(round(6996 * 100.0 / 10000, 1), 6996, 10000)
    assert c6996["status"] == "insufficient_sample"
    assert "69.96% < 70%" in c6996["note"]
    c8996 = classify_breadth_coverage(round(8996 * 100.0 / 10000, 1), 8996, 10000)
    assert c8996["status"] == "low_coverage"
    assert "89.96%" in c8996["note"]

    # Unified DuckDB path: 699 / 999 = 69.9699% (rounds to 70.0%) -> MUST stay insufficient_sample!
    db_b = LocalDatabase(path=tmp_path / "boundary.duckdb", layout=DataLayout.from_root(tmp_path / "bd"))
    db_b.initialize()
    bdays = days[-20:]
    with db_b.connect() as conn:
        for idx, d in enumerate(bdays):
            prev_d = bdays[idx - 1] if idx > 0 else date(2026, 11, 1)
            conn.execute(
                """INSERT INTO trading_calendar (exchange, trade_date, is_open, previous_open_date, session_no, source, source_batch_id)
                   VALUES ('SSE', ?, TRUE, ?, ?, 'akshare:test', 'b-0')""",
                [d, prev_d, idx + 1],
            )
        conn.executemany(
            """INSERT INTO security_master (security_id, exchange, symbol, name, list_date, status, source, source_batch_id)
               VALUES (?, 'SSE', ?, ?, DATE '2020-01-01', 'active', 'test', 'b-0')""",
            [(f"SSE.{600000 + i:06d}", f"{600000 + i:06d}", f"B{i}") for i in range(999)],
        )
        bar_rows = []
        for i in range(699):
            sid = f"SSE.{600000 + i:06d}"
            for k, d in enumerate(bdays):
                px = 10.0 + k * 0.1
                bar_rows.append((sid, d, "qfq", px, px, px, px, 1000.0, 10000.0, "b-0", "published"))
        conn.executemany(
            """INSERT INTO daily_bar
               (security_id, trade_date, adjustment, open, high, low, close, volume, amount, source_batch_id, quality_status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            bar_rows,
        )
    with db_b.connect(read_only=True) as conn:
        _, b_res = compute_breadth_from_duckdb(
            conn,
            bdays[-1].isoformat(),
            bdays[0].isoformat(),
            bdays[-1].isoformat(),
            calendar_days=[d.isoformat() for d in bdays],
            calendar_verified=True,
        )
    assert b_res["ma20"]["coverage"] == 70.0
    assert b_res["coverage_status"] == "insufficient_sample"
    assert "69.97% < 70%" in b_res["coverage_note"]


