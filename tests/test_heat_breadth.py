import pytest
from fastapi.testclient import TestClient
from test_web_workbench import _settings

from ai_quant_assistant.api.app import create_app
from ai_quant_assistant.providers.market_heat import HeatFeed
from ai_quant_assistant.research.heat_breadth import compute_breadth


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
    assert res["industry_breadth"]["up_count"] == 2  # 电子 avg=+1.0, 机械 avg=+2.0

    # Equal close to prior 251-day max must NOT count as new high.
    closes_hi = {"A": [10.0] * 251 + [10.0], "B": [10.0] * 251 + [10.01]}
    res_hi = compute_breadth(
        "2026-12-10",
        [dict(code="A", name="甲", change=0.0), dict(code="B", name="乙", change=0.1)],
        closes_hi,
    )
    assert res_hi["high252"]["count"] == 1 and res_hi["high252"]["denominator"] == 2


def test_breadth_strict_low_and_divergence():
    # Equal close to prior 59-day min must NOT count as 60d new low.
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

        # Empty real mode stays honest without fabricating MA20/252 highs.
        empty = client.get("/api/v1/market-heat/breadth").json()
        assert empty["ma20"]["rate"] is None and empty["dates"] == []

    from test_platform_operations import _settings as auth_settings

    sec = auth_settings(tmp_path / "auth", web_password="pw", web_session_secret="sec")
    with TestClient(create_app(sec)) as c:
        assert c.get("/market/heat/breadth", follow_redirects=False).status_code == 303
        assert c.get("/api/v1/market-heat/breadth").status_code == 401
