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
