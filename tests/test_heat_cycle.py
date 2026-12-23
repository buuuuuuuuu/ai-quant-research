import pytest
from fastapi.testclient import TestClient
from test_web_workbench import _settings

from ai_quant_assistant.api.app import create_app
from ai_quant_assistant.providers.market_heat import HeatFeed
from ai_quant_assistant.research.heat_cycle import compute_cycle


def test_cycle_fixed_sample_candidate_and_no_rewrite():
    # Task doc section 7 exact sample: S = [20, 20, 20, 30, 30, 30, 30]
    # Day 6: H=30, D=10 -> 修复 候选 1/2 (NOT rewritten!)
    # Day 7: H=30, D≈6.67 -> 确认修复
    obs = [
        {"date": f"2026-12-0{i + 1}", "score": s}
        for i, s in enumerate([20, 20, 20, 30, 30, 30, 30])
    ]
    res = compute_cycle(obs)
    rows = res["rows"]
    assert all(r["stage"] == "观察中" and r["temp_h"] is None for r in rows[:5])

    d6 = rows[5]
    assert d6["temp_h"] == 30.0
    assert d6["momentum_d"] == 10.0
    assert d6["candidate_stage"] == "修复"
    assert d6["candidate_progress"] == "1/2"
    assert d6["confirmed"] is False
    assert d6["stage"] == "观察中"

    d7 = rows[6]
    assert d7["temp_h"] == 30.0
    assert d7["momentum_d"] == pytest.approx(6.67, abs=0.01)
    assert d7["stage"] == "修复"
    assert d7["confirmed"] is True
    assert d7["streak_days"] == 1
    # Day 6 MUST NOT be retroactively rewritten.
    assert rows[5]["stage"] == "观察中" and rows[5]["candidate_progress"] == "1/2"


def test_cycle_instant_stages_gap_reset_and_no_future_leak():
    base = [
        {"date": f"2026-12-{d:02d}", "score": s}
        for d, s in enumerate([15, 16, 17, 18, 17, 16, 80, 82, 85, 86, 88, 90], start=1)
    ]
    cut = compute_cycle(base, cutoff="2026-12-10")
    extended = base + [
        {"date": "2026-12-13", "score": 0.0},
        {"date": "2026-12-14", "score": 100.0},
        {"date": "2026-12-15", "score": 0.0},
    ]
    full = compute_cycle(extended)
    # Prefix on or before cutoff MUST be strictly identical after appending extreme future rows!
    assert full["rows"][: len(cut["rows"])] == cut["rows"]

    # Instant 冰点 (day 6: H <= 20)
    assert full["rows"][5]["stage"] == "冰点" and full["rows"][5]["confirmed"] is True
    # Instant 高潮 (day 12: H >= 80 and D >= 0)
    assert full["rows"][11]["stage"] == "高潮" and full["rows"][11]["confirmed"] is True

    # Gap resets candidate & confirmed back to 观察中
    with_gap = base[:8] + [{"date": "2026-12-09", "score": None}] + base[8:]
    g = compute_cycle(with_gap)
    assert g["rows"][8]["stage"] == "观察中" and g["rows"][8]["missing_reason"] is not None
    assert g["rows"][9]["stage"] == "观察中"


def test_cycle_transitions_under_20_counts_only():
    obs = [{"date": f"2026-12-{d:02d}", "score": 15.0} for d in range(1, 12)]
    res = compute_cycle(obs)
    ice = next(r for r in res["transitions"]["rows"] if r["source"] == "冰点")
    assert ice["total_pairs"] < 20 and ice["sufficient"] is False
    assert all(c["rate"] is None for c in ice["cells"])


def test_cycle_halts_when_calendar_unverified():
    obs = [{"date": f"2026-12-{d:02d}", "score": 15.0} for d in range(1, 15)]
    res = compute_cycle(obs, calendar_verified=False)
    assert res["calendar_verified"] is False
    assert all(
        r["stage"] == "观察中" and not r["confirmed"] and r["temp_h"] is None for r in res["rows"]
    )
    assert all("暂停" in r["display_label"] for r in res["rows"])
    assert res["transitions"]["total_pairs"] == 0

    # Explicit calendar_gap resets warm-up buffer even when calendar_verified is True.
    gap_obs = obs[:8] + [{"date": "2026-12-10", "score": 15.0, "calendar_gap": True}] + obs[9:]
    gres = compute_cycle(gap_obs, calendar_verified=True)
    assert gres["rows"][8]["stage"] == "观察中" and gres["rows"][8]["confirmed"] is False


def test_cycle_api_demo_covers_all_six_stages_and_auth(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    monkeypatch.setattr(HeatFeed, "request", lambda *a, **kw: pytest.fail("read triggered network"))
    with TestClient(create_app(settings)) as client:
        page = client.get("/market/heat/cycle?demo=true")
        assert page.status_code == 200 and "六阶段情绪周期" in page.text
        data = client.get("/api/v1/market-heat/cycle?demo=true").json()
        stages_seen = {r["stage"] for r in data["rows"]}
        assert {"冰点", "修复", "发酵", "高潮", "分歧", "退潮"} <= stages_seen
        assert any(r["missing_reason"] for r in data["rows"])

        # P1-5: Switching to an earlier historical date truncates rows, transitions, and evidence!
        cut_day = data["dates"][20]
        cut = client.get(f"/api/v1/market-heat/cycle?demo=true&day={cut_day}").json()
        assert cut["cutoff"] == cut_day
        assert all(r["date"] <= cut_day for r in cut["rows"])
        assert cut["transitions"]["end_date"] is None or cut["transitions"]["end_date"] <= cut_day
        assert cut["evidence"]["date"] == cut_day

        # Hub real-metric summary strip endpoint.
        summ = client.get("/api/v1/market-heat/summary?demo=true").json()
        assert summ["demo"] is True
        assert "relay" in summ and "breadth" in summ and "cycle" in summ and "quality" in summ
        assert summ["breadth"]["ma20_rate"] is not None
        assert summ["quality"]["completeness_rate"] is not None

        empty = client.get("/api/v1/market-heat/cycle").json()
        assert (
            empty["rows"] == [] and empty["current"] is None and empty["calendar_verified"] is False
        )

    from test_platform_operations import _settings as auth_settings

    sec = auth_settings(tmp_path / "auth", web_password="pw", web_session_secret="sec")
    with TestClient(create_app(sec)) as c:
        assert c.get("/market/heat/cycle", follow_redirects=False).status_code == 303
        assert c.get("/api/v1/market-heat/cycle").status_code == 401
        assert c.get("/api/v1/market-heat/summary").status_code == 401


def test_trading_calendar_internal_gap_detected(tmp_path):
    from datetime import date

    from ai_quant_assistant.api.heat_research_routes import load_open_days_verified
    from ai_quant_assistant.storage.database import LocalDatabase
    from ai_quant_assistant.storage.layout import DataLayout

    settings = _settings(tmp_path)
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    with db.connect() as conn:
        # Session 1 -> Session 3 (missing session 2!)
        conn.executemany(
            """INSERT INTO trading_calendar
               (exchange, trade_date, is_open, previous_open_date, session_no, source, source_batch_id)
               VALUES ('SSE', ?, true, ?, ?, 'akshare', 'b1')""",
            [
                (date(2026, 12, 1), date(2026, 11, 30), 1),
                (date(2026, 12, 3), date(2026, 12, 2), 3),
            ],
        )
    days, ok = load_open_days_verified(db, "2026-12-01", "2026-12-03")
    assert days == ["2026-12-01", "2026-12-03"]
    assert ok is False


def _cycle_snap(day: str, lbc: int = 1, change: float = 10.0) -> dict:
    return dict(
        date=day,
        source="测试源",
        benchmark=0.5,
        warnings=[],
        stocks={
            "600001": dict(
                name="测试甲",
                industry="电子",
                price=10.0,
                change=change,
                amount=1e8,
                float_cap=1e9,
                turnover=2.0,
                trade_status="trading",
                is_st=False,
            )
        },
        up={"600001": lbc},
        up_meta={
            "600001": dict(
                lbc=lbc,
                fbt="09:30:00",
                open_count=0,
                zbc=0,
                seal_amount=1e6,
                seal_unit="元",
            )
        },
        down={},
        dt_meta={},
        zb={},
        yesterday_zt={},
    )


def test_hub_summary_strict_historical_date_no_fallback(tmp_path):
    """P0-1: Historical date != latest date MUST NOT silently fall back to latest date.
    Missing sub-domains MUST return status='unavailable' and date=None.
    """
    from datetime import date, timedelta

    from ai_quant_assistant.storage.database import LocalDatabase
    from ai_quant_assistant.storage.heat_archive import HeatArchiveStore
    from ai_quant_assistant.storage.layout import DataLayout
    from ai_quant_assistant.storage.market_heat import HeatStore

    settings = _settings(tmp_path)
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    store = HeatStore(settings.cache_dir)
    arch = HeatArchiveStore(settings.cache_dir)
    days = []
    cur = date(2025, 1, 2)
    while len(days) < 22:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    hist_day = days[-2]
    latest_day = days[-1]

    with db.connect() as conn:
        for idx, d in enumerate(days):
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
               VALUES ('SSE.600001', '600001', 'SSE', '测试甲', '2020-01-01', NULL, 'active', '电子', 'akshare', 'b1')"""
        )
        # Only populate qfq bars up to latest_day EXCEPT drop hist_day to prove no fallback!
        conn.executemany(
            """INSERT INTO daily_bar
               (security_id, trade_date, adjustment, open, high, low, close, volume, amount, source_batch_id, quality_status)
               VALUES ('SSE.600001', ?, 'qfq', 10.0, 10.0, 10.0, 10.0, 1000.0, 10000.0, 'b1', 'published')""",
            [(d,) for d in days if d != hist_day],
        )

    # Save archive & sentiment snapshots for BOTH hist_day and latest_day.
    for idx, d in enumerate([hist_day, latest_day]):
        snap = _cycle_snap(d.isoformat(), lbc=idx + 1)
        arch.save_close(snap)
        store.sentiment.save(snap)

    with TestClient(create_app(settings)) as client:
        # Query historical date where breadth bar is missing while relay & cycle exist!
        s_hist = client.get(f"/api/v1/market-heat/summary?day={hist_day.isoformat()}").json()
        assert s_hist["date"] == hist_day.isoformat()
        assert s_hist["relay"]["status"] == "ok"
        assert s_hist["relay"]["date"] == hist_day.isoformat()
        assert s_hist["cycle"]["status"] == "ok"
        assert s_hist["cycle"]["date"] == hist_day.isoformat()
        # MUST NOT fall back to latest_day for breadth!
        assert s_hist["breadth"]["status"] == "unavailable"
        assert s_hist["breadth"]["date"] is None
        assert s_hist["breadth"]["requested_date"] == hist_day.isoformat()
        assert s_hist["breadth"]["ma20_rate"] is None

        # Query a date missing from ALL sub-domains -> ALL unavailable, NO silent fallback!
        s_none = client.get("/api/v1/market-heat/summary?day=2024-01-02").json()
        for key in ("relay", "breadth", "cycle"):
            assert s_none[key]["status"] == "unavailable"
            assert s_none[key]["date"] is None
            assert s_none[key]["requested_date"] == "2024-01-02"


def test_cycle_contemporaneous_evidence_real_metrics_and_run_due(tmp_path):
    """P1-6: Cycle evidence exposes real numeric relay/breadth/opinion metrics on exact cutoff."""
    from datetime import date, timedelta

    from ai_quant_assistant.storage.database import LocalDatabase
    from ai_quant_assistant.storage.heat_archive import HeatArchiveStore
    from ai_quant_assistant.storage.layout import DataLayout
    from ai_quant_assistant.storage.live_opinion import LiveOpinionStore
    from ai_quant_assistant.storage.market_heat import HeatStore, _atomic_write

    settings = _settings(tmp_path)
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    store = HeatStore(settings.cache_dir)
    arch = HeatArchiveStore(settings.cache_dir)
    days = []
    cur = date(2025, 2, 3)
    while len(days) < 22:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    prev_day = days[-2]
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
        conn.execute(
            """INSERT INTO security_master
               (security_id, symbol, exchange, name, list_date, delist_date, status, industry, source, source_batch_id)
               VALUES ('SSE.600001', '600001', 'SSE', '测试甲', '2020-01-01', NULL, 'active', '电子', 'akshare', 'b1')"""
        )
        conn.executemany(
            """INSERT INTO daily_bar
               (security_id, trade_date, adjustment, open, high, low, close, volume, amount, source_batch_id, quality_status)
               VALUES ('SSE.600001', ?, 'qfq', ?, ?, ?, ?, 1000.0, 10000.0, 'b1', 'published')""",
            [
                (
                    d,
                    10.0 if d != target else 11.0,
                    10.0 if d != target else 11.0,
                    10.0 if d != target else 11.0,
                    10.0 if d != target else 11.0,
                )
                for d in days
            ],
        )

    for d in days:
        snap = _cycle_snap(d.isoformat(), lbc=2 if d == target else 1)
        store.sentiment.save(snap)
        if d in (prev_day, target):
            arch.save_close(snap)

    # Persist one ready live-opinion channel strictly on target day.
    op = LiveOpinionStore(store)
    _atomic_write(
        op.root,
        op.path(target.isoformat()),
        [{"day": target.isoformat()}],
        b"live",
        dict(day=target.isoformat(), sources={"vote": {"status": "ready", "count": 100}}),
    )

    with TestClient(create_app(settings)) as client:
        res = client.get(f"/api/v1/market-heat/cycle?day={target.isoformat()}").json()
        ev = res["evidence"]
        assert ev["date"] == target.isoformat()
        assert ev["relay_status"] == "ok"
        assert ev["one_to_two_rate"] == 100.0
        assert ev["one_to_two_num"] == 1 and ev["one_to_two_den"] == 1
        assert ev["breadth_status"] == "ok"
        assert ev["ma20_rate"] == 100.0
        assert ev["ma20_num"] == 1 and ev["ma20_den"] == 1
        assert ev["opinion_status"] == "partial"
        assert ev["opinion_channels_ready"] == 1

        # Smoke test run-due route (LiveOpinionStore(store) construction path).
        due = client.post("/api/v1/market-heat/quality/schedules/run-due", json={"confirm": True})
        assert due.status_code == 200
