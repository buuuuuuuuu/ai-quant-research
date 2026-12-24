import pytest
from fastapi.testclient import TestClient
from test_web_workbench import _settings

from ai_quant_assistant.api.app import create_app
from ai_quant_assistant.providers.market_heat import HeatFeed
from ai_quant_assistant.research.heat_relay import compute_relay


def test_promotion_fixed_sample_and_missing_prev_day():
    # Yesterday first-boards A,B,C,D,E; today A,C promote to 2-board; new first-board F must NOT enter num/den.
    prev = dict(
        stocks={c: dict(name=c, change=10.0) for c in "ABCDE"},
        up={c: 1 for c in "ABCDE"},
        zb={},
        down={},
    )
    today = dict(
        stocks={
            "A": dict(name="A", change=10.0),
            "B": dict(name="B", change=4.0),
            "C": dict(name="C", change=10.0),
            "D": dict(name="D", change=-5.0),
            "E": dict(name="E", change=-9.0),
            "F": dict(name="F", change=10.0),
        },
        up={"A": 2, "C": 2, "F": 1},
        up_meta={
            "A": dict(lbc=2, fbt="09:30:00", open_count=0, seal_amount=1e7),
            "C": dict(lbc=2, fbt="09:45:00", open_count=1, seal_amount=5e6),
            "F": dict(lbc=1, fbt="10:15:00", open_count=None, seal_amount=2e6),
        },
        zb={},
        down={},
    )
    res = compute_relay("2026-12-11", "2026-12-10", today, prev)
    p12 = res["promotions"]["one_to_two"]
    assert p12["numerator"] == 2 and p12["denominator"] == 5 and p12["rate"] == 40.0
    # Reseal ratio: known_open=2 (A=0, C=1; F=None excluded), resealed=1 -> 50.0%
    sq = res["seal_quality"]
    assert sq["known_open_count"] == 2 and sq["resealed_count"] == 1 and sq["reseal_rate"] == 50.0
    assert sq["seal_unit"] == "元"

    # Missing previous trading day -> promotion rate is None (不可计算).
    no_prev = compute_relay("2026-12-11", None, today, None)
    assert no_prev["can_compare"] is False
    assert no_prev["promotions"]["one_to_two"]["rate"] is None


def test_yesterday_returns_fixed_sample_and_limit_down_continuation():
    # +10%, +4%, 0%, -5%, -9% -> mean 0%, median 0%, up 2/5, down<=-5% 2/5.
    prev = dict(
        stocks={c: dict(name=c, change=10.0) for c in "ABCDE"},
        up={c: 1 for c in "ABCDE"},
        zb={},
        down={"X", "Y"},
    )
    today = dict(
        stocks={
            "A": dict(name="A", change=10.0),
            "B": dict(name="B", change=4.0),
            "C": dict(name="C", change=0.0),
            "D": dict(name="D", change=-5.0),
            "E": dict(name="E", change=-9.0),
        },
        up={"A": 2},
        zb={},
        down={"X", "Z"},
    )
    res = compute_relay("2026-12-11", "2026-12-10", today, prev)
    y = res["yesterday_zt_summary"]
    assert y["valid_count"] == 5 and y["target_count"] == 5
    assert y["mean"] == 0.0 and y["median"] == 0.0
    assert y["up_count"] == 2 and y["up_rate"] == 40.0
    assert y["down5_count"] == 2 and y["down5_rate"] == 40.0
    assert res["limit_down_continuation"] == {"numerator": 1, "denominator": 2, "rate": 50.0}


def test_ladder_gap_and_unmatched_not_zero():
    today = dict(
        stocks={"A": dict(name="A", change=10.0), "B": dict(name="B", change=10.0)},
        up={"A": 4, "B": 1},
        up_meta={"A": dict(lbc=4, fbt="09:25:00"), "B": dict(lbc=1, fbt="09:40:00")},
        zb={},
        down={},
    )
    prev = dict(stocks={}, up={"A": 3, "MISS": 1}, zb={}, down={})
    res = compute_relay("2026-12-11", "2026-12-10", today, prev)
    heights = [(r["height"], r["count"], r["gap"]) for r in res["ladder"]]
    assert heights == [(4, 1, False), (3, 0, True), (2, 0, True), (1, 1, False)]
    # MISS has no today quote -> fate is 未知, NOT counted as 0% return.
    assert res["fate_counts"]["unknown"] == 1
    assert res["yesterday_zt_summary"]["valid_count"] == 1
    assert res["yesterday_zt_summary"]["target_count"] == 2


def test_cross_pool_conflict_pauses_promotion_rate():
    prev = dict(
        stocks={c: dict(name=c, change=10.0) for c in "ABC"},
        up={"A": 1, "B": 1, "C": 1},
        zb={},
        down={},
    )
    # A appears in BOTH up and zb today -> conflict! Must NOT count as promoted and rate pauses.
    today = dict(
        stocks={
            "A": dict(name="A", change=10.0),
            "B": dict(name="B", change=10.0),
            "C": dict(name="C", change=2.0),
        },
        up={"A": 2, "B": 2},
        zb={"A": dict(fbt="09:55:00", open_count=2)},
        down={},
    )
    res = compute_relay("2026-12-11", "2026-12-10", today, prev)
    p12 = res["promotions"]["one_to_two"]
    assert p12["rate"] is None
    assert p12["conflicts"] == 1
    assert p12["numerator"] == 1  # Only clean B counted; conflicting A excluded!
    assert p12["denominator"] == 3
    assert res["fate_counts"]["conflict"] == 1
    assert res["fate_counts"]["promoted"] == 1
    assert res["conflict_evidence"] and res["conflict_evidence"][0]["code"] == "A"
    assert "up_and_zb" in res["conflict_evidence"][0]["flags"]


def test_relay_api_demo_readonly_and_auth(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    monkeypatch.setattr(HeatFeed, "request", lambda *a, **kw: pytest.fail("read triggered network"))
    with TestClient(create_app(settings)) as client:
        page = client.get("/market/heat/relay?demo=true")
        assert page.status_code == 200 and "短线接力" in page.text
        data = client.get("/api/v1/market-heat/relay?demo=true&days=30").json()
        assert data["demo"] is True and data["dates"]
        assert "one_to_two" in data["promotions"]
        assert "conflict_evidence" in data
        assert len(data["history"]) <= 30

        empty = client.get("/api/v1/market-heat/relay").json()
        assert empty["dates"] == [] and empty["date"] is None

    from test_platform_operations import _settings as auth_settings

    sec = auth_settings(tmp_path / "auth", web_password="pw", web_session_secret="sec")
    with TestClient(create_app(sec)) as c:
        assert c.get("/market/heat/relay", follow_redirects=False).status_code == 303
        assert c.get("/api/v1/market-heat/relay").status_code == 401


def test_relay_calendar_gap_and_tail_missing(tmp_path):
    """P0-2: 12-11 首板, 12-14 日历缺失, 12-15 二板 -> MUST NOT output 一进二 100%!"""
    from datetime import date

    from ai_quant_assistant.storage.database import LocalDatabase
    from ai_quant_assistant.storage.heat_archive import HeatArchiveStore
    from ai_quant_assistant.storage.layout import DataLayout

    settings = _settings(tmp_path)
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    arch = HeatArchiveStore(settings.cache_dir)

    def _snap(day, lbc):
        return dict(
            date=day,
            source="test",
            benchmark=0.5,
            stocks={
                "600001": dict(
                    name="甲",
                    industry="电子",
                    price=10.0,
                    change=10.0,
                    amount=1e7,
                    float_cap=1e8,
                    turnover=2.0,
                    trade_status="trading",
                    is_st=False,
                )
            },
            up={"600001": lbc},
            up_meta={
                "600001": dict(
                    lbc=lbc, fbt="09:30:00", open_count=0, seal_amount=1e6, seal_unit="元"
                )
            },
            down={},
            dt_meta={},
            zb={},
            yesterday_zt={},
        )

    arch.save_close(_snap("2026-12-11", 1))
    arch.save_close(_snap("2026-12-15", 2))

    # Case 1: 12-14 missing in middle (session_no jumps 1 -> 3) -> MUST pause promotion rate!
    with db.connect() as conn:
        conn.executemany(
            """INSERT INTO trading_calendar
               (exchange, trade_date, is_open, previous_open_date, session_no, source, source_batch_id)
               VALUES ('SSE', ?, true, ?, ?, 'akshare', 'b1')""",
            [
                (date(2026, 12, 11), date(2026, 12, 10), 1),
                (date(2026, 12, 15), date(2026, 12, 14), 3),
            ],
        )
    with TestClient(create_app(settings)) as client:
        r = client.get("/api/v1/market-heat/relay?day=2026-12-15")
        assert r.status_code == 200
        body = r.json()
        assert body["calendar_verified"] is False
        assert body["can_compare"] is False
        assert body["promotions"]["one_to_two"]["rate"] is None

    # Case 2: selected date 2026-12-15 missing at TAIL of calendar -> NO TypeError!
    with db.connect() as conn:
        conn.execute("DELETE FROM trading_calendar WHERE trade_date = DATE '2026-12-15'")
    with TestClient(create_app(settings)) as client:
        r2 = client.get("/api/v1/market-heat/relay?day=2026-12-15")
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["date"] == "2026-12-15"
        assert b2["calendar_verified"] is False
        assert b2["promotions"]["one_to_two"]["rate"] is None


def test_yzt_carryover_anomaly_comparable_vs_raw():
    """MARKET-HEAT-10A P0-3: generic carry-over anomaly (absent T-1 quote + 00:00:00 / stalled lbc).

    Mirrors the Dec 21–23 discrepancy structure without hardcoding any stock code:
    31 clean stocks averaging +1.8516% + 1 anomalous carry-over stock at -9.98% = 32 stocks averaging +1.4819%.
    """
    clean_codes = [f"C{i:02d}" for i in range(31)]
    anom = "X99"
    prev_prev = dict(
        stocks={c: dict(name=c, change=10.0) for c in clean_codes + [anom]},
        up={anom: 2},
        up_meta={anom: dict(lbc=2, fbt="10:16:50", lbt="10:16:50", zbc=0)},
        zb={},
        down={},
    )
    prev = dict(
        # `anom` is ABSENT from prev['stocks'] while remaining in prev['up'] with 00:00:00 & stalled lbc=2.
        stocks={c: dict(name=c, change=10.0) for c in clean_codes},
        up={**{c: 1 for c in clean_codes}, anom: 2},
        up_meta={
            **{c: dict(lbc=1, fbt="09:40:00", lbt="09:40:00", zbc=0) for c in clean_codes},
            anom: dict(lbc=2, fbt="00:00:00", lbt="00:00:00", zbc=0),
        },
        zb={},
        down={},
    )
    today = dict(
        stocks={
            **{c: dict(name=c, change=1.8516) for c in clean_codes},
            anom: dict(name="ST异常", change=-9.98),
        },
        up={},
        up_meta={},
        zb={},
        down={},
    )
    res = compute_relay("2026-12-23", "2026-12-22", today, prev, prev_prev=prev_prev)
    y = res["yesterday_zt_summary"]
    assert y["raw_valid_count"] == 32
    assert y["raw_mean"] == 1.48
    assert y["comparable_valid_count"] == 31
    assert y["comparable_mean"] == 1.85
    assert len(res["anomaly_evidence"]) == 1
    ev = res["anomaly_evidence"][0]
    assert ev["code"] == anom
    assert "absent_in_prev_quotes" in ev["flags"]
    assert "zero_seal_time" in ev["flags"]
    assert "prev_lbc_stalled_2_to_2" in ev["flags"]
    assert "32 家" in y["discrepancy_note"] and "31 家" in y["discrepancy_note"]

    # Review #1: Even if anomalous stock appears in today's up_t with lbc = p_lbc + 1,
    # it MUST NOT count as promoted success, raw denominator stays preserved, and rate pauses!
    today_with_anom_up = {
        **today,
        "up": {anom: 3},
        "up_meta": {anom: dict(lbc=3, fbt="09:35:00", lbt="09:35:00", zbc=0)},
    }
    res_paused = compute_relay(
        "2026-12-23", "2026-12-22", today_with_anom_up, prev, prev_prev=prev_prev
    )
    p23 = res_paused["promotions"]["two_to_three"]
    assert p23["denominator"] == 1
    assert p23["numerator"] == 0
    assert p23["rate"] is None
    assert p23["conflicts"] == 1
    assert "异常结转" in p23["reason"]
    anom_fate = next(f for f in res_paused["fates"] if f["code"] == anom)
    assert anom_fate["fate"] == "结转异常" and anom_fate["conflict"] is True
    assert "absent_in_prev_quotes" in anom_fate["conflict_flags"]


def test_relay_archive_roundtrip_uses_in_universe(tmp_path):
    """Review #2: Full archive write -> read -> relay chain distinguishes real quotes via in_universe."""
    from datetime import date

    from ai_quant_assistant.storage.database import LocalDatabase
    from ai_quant_assistant.storage.heat_archive import HeatArchiveStore
    from ai_quant_assistant.storage.layout import DataLayout

    settings = _settings(tmp_path)
    db = LocalDatabase(path=settings.duckdb_path, layout=DataLayout.from_root(settings.data_dir))
    db.initialize()
    with db.connect() as conn:
        for idx, d in enumerate((date(2026, 12, 21), date(2026, 12, 22), date(2026, 12, 23))):
            prev_d = date(2026, 12, 20 + idx) if idx > 0 else date(2026, 12, 18)
            conn.execute(
                """INSERT INTO trading_calendar (exchange, trade_date, is_open, previous_open_date, session_no, source, source_batch_id)
                   VALUES ('SSE', ?, TRUE, ?, ?, 'akshare:test', 'b-0')""",
                [d, prev_d, idx + 1],
            )

    arch = HeatArchiveStore(settings.cache_dir)
    # T-2: normal quote & lbc=2
    arch.save_close(
        dict(
            date="2026-12-21",
            source="test",
            benchmark=0.0,
            stocks={
                "000001": dict(name="正常", price=10.0, change=10.0, amount=1e7, trade_status="trading"),
                "999001": dict(name="异常", price=10.0, change=10.0, amount=1e7, trade_status="trading"),
            },
            up={"999001": 2},
            up_meta={"999001": dict(lbc=2, fbt="10:16:50", lbt="10:16:50", zbc=0)},
            zb={},
            down={},
            yesterday_zt={},
        )
    )
    # T-1: 999001 is ABSENT from stocks (in_universe=False in archive!) yet carries change=10.0 in up_meta!
    arch.save_close(
        dict(
            date="2026-12-22",
            source="test",
            benchmark=0.0,
            stocks={
                "000001": dict(name="正常", price=11.0, change=10.0, amount=1e7, trade_status="trading"),
            },
            up={"000001": 1, "999001": 2},
            up_meta={
                "000001": dict(lbc=1, fbt="09:40:00", lbt="09:40:00", zbc=0),
                "999001": dict(lbc=2, fbt="00:00:00", lbt="00:00:00", zbc=0, change=10.0, price=10.0),
            },
            zb={},
            down={},
            yesterday_zt={},
        )
    )
    # T: 999001 reappears in stocks and up_t with lbc=3 -> must NOT count as promoted!
    arch.save_close(
        dict(
            date="2026-12-23",
            source="test",
            benchmark=0.0,
            stocks={
                "000001": dict(name="正常", price=12.1, change=10.0, amount=1e7, trade_status="trading"),
                "999001": dict(name="异常", price=9.0, change=-9.98, amount=1e7, trade_status="trading"),
            },
            up={"000001": 2, "999001": 3},
            up_meta={
                "000001": dict(lbc=2, fbt="09:35:00", lbt="09:35:00", zbc=0),
                "999001": dict(lbc=3, fbt="09:31:00", lbt="09:31:00", zbc=0),
            },
            zb={},
            down={},
            yesterday_zt={},
        )
    )
    with TestClient(create_app(settings)) as client:
        data = client.get("/api/v1/market-heat/relay?day=2026-12-23").json()
    assert data["promotions"]["one_to_two"]["rate"] == 100.0
    p23 = data["promotions"]["two_to_three"]
    assert p23["denominator"] == 1 and p23["numerator"] == 0 and p23["rate"] is None
    assert p23["conflicts"] == 1
    assert any(a["code"] == "999001" and "absent_in_prev_quotes" in a["flags"] for a in data["anomaly_evidence"])


