from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from test_web_workbench import _settings

from ai_quant_assistant.api.app import create_app
from ai_quant_assistant.providers.market_heat import SHANGHAI, FeedError, HeatFeed
from ai_quant_assistant.research.market_heat import compute, score
from ai_quant_assistant.storage.market_heat import HeatStore


def sample(day="2026-12-10"):
    return dict(
        date=day,
        count=2,
        benchmark=1,
        warnings=[],
        up={"600001": 2},
        down={},
        ranks={"600001": 5},
        stocks={
            "600001": dict(name="甲", industry="钢铁", change=5, amount=300),
            "600002": dict(name="乙", industry="钢铁", change=-1, amount=100),
        },
        concepts={"BK0001": dict(name="样例", members=["600001", "600002"])},
    )


def test_user_example_and_missing_weights():
    total, parts, weight = score([95, 90, 85, 95, 80, 90], [""] * 6)
    assert weight == 100 and total == 90
    assert [p["points"] for p in parts] == [23.75, 18, 17, 14.25, 8, 9]
    total, parts, weight = score([95, 90, 85, 95, 80, None], [""] * 6)
    assert total == 90 and weight == 90 and parts[-1]["points"] is None
    assert sum(p["points"] or 0 for p in parts) == pytest.approx(total)
    assert score([95, 90, None, 95, 80, 90], [""] * 6)[0] is None


def test_calculate_evidence_and_prior_only():
    s = sample()
    rows = compute(s, [{"BK0001": {"amount": 200, "excess": -1}}])
    r = rows["BK0001"]
    assert (r["amount"], r["change"], r["up"], r["repeats"]) == (400, 2, 1, 1)
    assert [p["raw"] for p in r["parts"]] == [100, 60, 50, 100, 50, 100]
    assert r["score"] == 77
    assert "200" in r["parts"][0]["reason"]
    assert rows["600001"]["parts"][2]["raw"] == 50
    assert rows["600001"]["parts"][5]["raw"] == 96
    assert rows["600002"]["parts"][5]["raw"] == 0
    s.update(ranks=None, up=None, down=None)
    r = compute(s, [])["market"]
    assert r["weight"] == 40 and r["score"] == 55
    assert r["up"] is None and r["down"] is None
    assert [p["points"] for p in r["parts"]] == [None, 30, 25, None, None, None]


def test_snapshot_isolation_and_history(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    store = HeatStore(settings.cache_dir)
    first = sample()
    store.save(first)
    with pytest.raises(ValueError):
        store.save(first)
    second = sample("2026-12-11")
    second["concepts"] = {}
    second.update(up=None, down=None, ranks=None)
    store.save(second)
    third = sample("2026-12-14")
    third["concepts"]["BK0001"]["members"] = ["600002"]
    store.save(third)
    monkeypatch.setattr(HeatFeed, "request", lambda *a, **kw: pytest.fail("read started network"))
    with TestClient(create_app(settings)) as client:
        for path in ("/market/heat", "/market/heat?demo=true"):
            page = client.get(path)
            assert "市场热度" in page.text and "market-heat.js?v=" in page.text
        api = "/api/v1/market-heat"
        assert client.get(api + "?day=2026-12-13").status_code == 404
        assert client.post(api + "/refresh", json={"confirm": False}).status_code == 422
        assert client.post(api + "/refresh", json={"confirm": 1}).status_code == 422
        before = client.get(api + "?day=2026-12-10").json()
        assert len(before["rotation"]) == 1
        assert before["boards"][0]["weight"] == 65
        assert client.get(api + "?day=2026-12-11").json()["market"]["up"] is None
        assert before["meta"]["date"] == "2026-12-10"
        history = client.get(api + "/history?key=BK0001&day=2026-12-14").json()["items"]
        assert len(history) == 3 and history[1]["parts"] == [] and history[1]["score"] is None
        assert history[0]["score"] == before["boards"][0]["score"]
        assert len(client.get(api + "/members?key=BK0001&day=2026-12-10").json()) == 2
        assert len(client.get(api + "/members?key=BK0001&day=2026-12-14").json()) == 1
        assert client.get(api + "/members?key=BK0001&day=2026-12-11").status_code == 404
        assert client.get(api + "/history?key=BK0001&day=2026-12-10").json()["items"] == history[:1]
        assert (
            client.get(api + "/history?key=market&day=2026-12-10&demo=true").json()["items"][-1][
                "weight"
            ]
            == 100
        )


def test_explicit_refresh_saved_and_failed_refresh_retains_old(tmp_path, monkeypatch):
    api = "/api/v1/market-heat"
    settings = _settings(tmp_path)
    calls = []

    def refresh(self, report):
        calls.append(1)
        if len(calls) > 1:
            raise FeedError("缺少今日数据")
        self.save(sample())
        return "2026-12-10"

    monkeypatch.setattr(HeatStore, "refresh", refresh)
    with TestClient(create_app(settings)) as c:
        assert c.get(api).json() == {"dates": []}
        assert c.get(api + "?demo=true").json()["meta"]["source"] == "模拟数据"
        assert c.get(api).json() == {"dates": []}
        assert calls == []
        for state in ("done", "error"):
            assert c.post(api + "/refresh", json={"confirm": True}).status_code == 202
            assert c.get(api + "/status").json()["state"] == state
            assert c.get(api).json()["dates"] == ["2026-12-10"]


def test_feed_pagination_date_and_optional_coverage(monkeypatch):
    now = datetime(2026, 12, 10, 16, 0, tzinfo=SHANGHAI)
    feed = HeatFeed(now)

    def reply(url, params=None, body=None):
        if "kline" in url:
            return {"code": "000300", "klines": ["2026-12-10,1,2,3,4,5,6,7,1.2"]}
        if "clist" in url:
            if params["fs"].startswith("m:90"):
                return {"total": 1, "diff": [{"f12": "BK0001", "f14": "示例"}]}
            if params["fs"].startswith("b:"):
                return {"total": 1, "diff": [{"f12": "600001"}]}
            start = (params["pn"] - 1) * 100
            return {
                "total": 1100,
                "diff": [
                    dict(
                        f12=str(600000 + i),
                        f14="样本",
                        f6=300,
                        f100="行业",
                        f3=1.2,
                        f124=now.timestamp() - (86400 if i == 0 else 0),
                    )
                    for i in range(start, start + 100)
                ],
            }
        if "ZTPool" in url:
            return {"pool": [{"c": "600001", "lbc": 2}], "tc": 1}
        raise FeedError("模拟失败")

    monkeypatch.setattr(feed, "request", reply)
    result = feed.fetch(lambda _: None)
    assert result["benchmark"] == 1.2 and len(result["stocks"]) == 1099
    assert result["up"] == {"600001": 2}
    assert result["ranks"] is None and result["down"] is None and len(result["warnings"]) == 2
    assert result["concepts"]["BK0001"]["members"] == ["600001"]
    monkeypatch.setattr(feed, "request", lambda *args: {"total": 5, "diff": [{"f12": "600001"}]})
    with pytest.raises(FeedError, match="重复"):
        feed.listing("test")
    monkeypatch.setattr(
        feed,
        "request",
        lambda *args: {"code": "000300", "klines": ["2026-12-09,1,2,3,4,5,6,7,1.2"]},
    )
    with pytest.raises(FeedError, match="今日"):
        feed.benchmark()
    with pytest.raises(FeedError, match="15 点"):
        HeatFeed(now.replace(hour=14)).fetch(lambda _: None)


def test_partial_data_rounded_and_stale_inputs_never_published(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    store = HeatStore(settings.cache_dir)
    store.save(sample())
    old = store.path("2026-12-10").read_bytes()

    def fail(*args, **kwargs):
        raise OSError("out of space")

    monkeypatch.setattr("ai_quant_assistant.storage.market_heat.pq.write_table", fail)
    with pytest.raises(OSError):
        store.save(sample("2026-12-11"))
    assert store.dates() == ["2026-12-10"]
    assert store.path("2026-12-10").read_bytes() == old
    for values in [[56.17, 44.33, 77.28, 3, 0, None], [99, 60, 27, 94, 100, 44.44]]:
        total, parts, _ = score(values, [""] * 6)
        assert sum(p["points"] or 0 for p in parts) == pytest.approx(total)


def test_market_heat_requires_auth(tmp_path):
    from test_platform_operations import _settings as authenticated

    settings = authenticated(
        tmp_path, web_password="test-password", web_session_secret="test-secret"
    )
    with TestClient(create_app(settings)) as c:
        assert c.get("/market/heat", follow_redirects=False).status_code == 303
        for route in ("", "/history", "/status", "/members"):
            assert c.get("/api/v1/market-heat" + route).status_code == 401
        assert c.post("/api/v1/market-heat/refresh", json={"confirm": True}).status_code == 401
