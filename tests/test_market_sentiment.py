from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from test_web_workbench import _settings

from ai_quant_assistant.api.app import create_app
from ai_quant_assistant.providers.market_heat import SHANGHAI, FeedError, HeatFeed
from ai_quant_assistant.research.market_sentiment import (
    assign_member_roles,
    compute_boards,
    compute_sentiment,
    is_statistical_concept,
    pick_extra_concepts,
)
from ai_quant_assistant.storage.market_heat import HeatStore


def _make_v2_snapshot(day="2026-12-10", benchmark=0.5, extra_boost=0.0):
    stocks = {}
    for i in range(1, 13):
        code = f"6000{i:02d}"
        stocks[code] = dict(
            name=f"示例{i}",
            industry="电子" if i <= 6 else "机械",
            change=(10.0 if i == 1 else 6.0 if i == 2 else -1.5 if i == 6 else 1.5 + extra_boost),
            amount=1000.0 * (13 - i),
        )
    up = {"600001": 3, "600002": 1}
    up_meta = {
        "600001": dict(lbc=3, fbt="09:32:00", lbt="09:35:00", zbc=1),
        "600002": dict(lbc=1, fbt="10:15:00", lbt="10:15:00", zbc=0),
    }
    zb = {"600003": dict(fbt="10:05:00", zbc=2)}
    yesterday_zt = {"600001": dict(change=10.0, lbc=2), "600004": dict(change=1.5, lbc=1)}
    down = {"600012": 1}
    ranks = {"600001": 3, "600005": 22}
    board_quotes = [
        dict(
            code="IND001",
            kind="industry",
            name="电子",
            change=2.5 + extra_boost,
            amount=50000.0 * (1.0 + extra_boost * 0.1),
            turnover=4.2,
            adv=18,
            dec=4,
            leader_name="示例1",
            leader_code="600001",
            leader_change=10.0,
        ),
        dict(
            code="IND002",
            kind="industry",
            name="机械",
            change=-1.2,
            amount=12000.0,
            turnover=1.1,
            adv=3,
            dec=15,
            leader_name="示例7",
            leader_code="600007",
            leader_change=1.5,
        ),
        dict(
            code="BK0001",
            kind="concept",
            name="人工智能",
            change=3.0 + extra_boost,
            amount=60000.0 * (1.0 + extra_boost * 0.1),
            turnover=4.5,
            adv=20,
            dec=5,
            leader_name="示例1",
            leader_code="600001",
            leader_change=10.0,
        ),
        dict(
            code="BK0002",
            kind="concept",
            name="冷门主题",
            change=-2.0,
            amount=8000.0,
            turnover=0.8,
            adv=2,
            dec=16,
            leader_name="示例7",
            leader_code="600007",
            leader_change=1.5,
        ),
        dict(
            code="BK0003",
            kind="concept",
            name="小微概念",
            change=-3.0,
            amount=1000.0,
            turnover=0.5,
            adv=1,
            dec=4,  # count=5 < 10, excluded from cold ranking
            leader_name="示例8",
            leader_code="600008",
            leader_change=1.0,
        ),
        dict(
            code="BK9001",
            kind="concept",
            name="昨日涨停",
            change=2.2,
            amount=90000.0,
            turnover=6.0,
            adv=40,
            dec=10,
            leader_name="示例1",
            leader_code="600001",
            leader_change=10.0,
        ),
    ]
    return dict(
        date=day,
        source="东方财富",
        benchmark=benchmark,
        stocks=stocks,
        up=up,
        up_meta=up_meta,
        down=down,
        zb=zb,
        yesterday_zt=yesterday_zt,
        ranks=ranks,
        concepts={
            "BK0001": dict(name="人工智能", members=["600001", "600002", "600003", "600006"])
        },
        board_quotes=board_quotes,
        extra_members={"BK0002": ["600007", "600008", "600012"]},
        count=len(stocks),
        warnings=[],
    )


def test_plan_hand_calculated_money_effect_example():
    # Plan section 4.3 hand-calculated example:
    # adv 3200 / dec 1800 -> 64 (w25 = 16)
    # up 80 / down 20 -> 80 (w20 = 16)
    # up 80 / zb 20 -> 80 (w15 = 12)
    # yesterday_zt_change +2.5% -> 75 (w20 = 15)
    # max_lbc 5 -> 80 (w10 = 8)
    # amount_ratio 1.1 -> 55 (w10 = 5.5)
    # Total = 72.50
    res = compute_sentiment(
        {
            "adv": 3200,
            "dec": 1800,
            "up_count": 80,
            "down_count": 20,
            "zb_count": 20,
            "max_lbc": 5,
            "yesterday_zt_change": 2.5,
            "amount": 1100.0,
        },
        [{"amount": 1000.0}],
    )
    assert res["weight"] == 100
    assert res["score"] == 72.5
    assert [p["points"] for p in res["parts"]] == [16.0, 16.0, 12.0, 15.0, 8.0, 5.5]
    assert res["seal_rate"] == 80.0
    assert res["amount_ratio"] == 1.1
    assert res["enthusiasm"]["score"] is None
    assert res["enthusiasm"]["status"] == "unavailable"


def test_sentiment_missing_weights_and_cutoff():
    # Missing zb, yesterday_zt, history -> adv(25) + ud(20) + height(10) = 55 < 60 -> no score.
    low = compute_sentiment(
        {"adv": 3000, "dec": 2000, "up_count": 60, "down_count": 10, "max_lbc": 3},
        [],
    )
    assert low["weight"] == 55
    assert low["score"] is None
    assert "60%" in low["summary"]

    # With zb added -> weight 70 >= 60 -> valid score re-weighted cleanly.
    ok = compute_sentiment(
        {
            "adv": 3000,
            "dec": 2000,
            "up_count": 60,
            "down_count": 10,
            "zb_count": 20,
            "max_lbc": 3,
        },
        [],
    )
    assert ok["weight"] == 70
    assert ok["score"] is not None
    assert sum(p["points"] or 0 for p in ok["parts"]) == pytest.approx(ok["score"])
    assert ok["yesterday_zt_change"] is None


def test_statistical_concepts_and_board_scoring():
    assert is_statistical_concept("昨日涨停")
    assert is_statistical_concept("融资融券")
    assert is_statistical_concept("HS300_")
    assert not is_statistical_concept("人工智能")

    snap = _make_v2_snapshot()
    day1 = compute_boards(snap["board_quotes"], snap["benchmark"], [])
    by_key = {r["key"]: r for r in day1}
    assert by_key["BK9001"]["is_stat"] is True
    assert by_key["BK0001"]["is_stat"] is False
    # Cold-start day 1: relative strength (30) + breadth (25) = 55 >= 40
    assert by_key["BK0001"]["weight"] == 55
    assert by_key["BK0001"]["score"] is not None
    assert by_key["BK0001"]["delta5"] is None
    assert by_key["BK0001"]["quadrant"] == "leading"
    assert by_key["BK0002"]["quadrant"] == "weak"

    # Build 2 prior days so delta5 and turnover/amount ratios become active
    p1 = {
        r["key"]: {
            "amount": r["amount"],
            "turnover": r["turnover"],
            "score": 50.0,
            "top10": r["top10"],
        }
        for r in day1
    }
    p2 = {
        r["key"]: {
            "amount": r["amount"],
            "turnover": r["turnover"],
            "score": 60.0,
            "top10": r["top10"],
        }
        for r in day1
    }
    day3 = compute_boards(
        snap["board_quotes"], snap["benchmark"], [p1, p2], extra_members=snap["extra_members"]
    )
    b3 = {r["key"]: r for r in day3}
    assert b3["BK0001"]["weight"] == 100
    assert b3["BK0001"]["delta5"] == pytest.approx(b3["BK0001"]["score"] - 55.0)
    assert b3["BK0001"]["streak"] == 3
    assert b3["BK0002"]["has_detail"] is True

    # pick_extra_concepts excludes statistical concepts and tiny (<10) cold boards
    picked = pick_extra_concepts(snap["board_quotes"], snap["benchmark"], hot_n=1, cold_n=1)
    assert "BK9001" not in picked
    assert "BK0003" not in picked
    assert "BK0001" in picked and "BK0002" in picked


def test_assign_member_roles():
    members = [
        dict(key="600001", name="甲", change=10.0, amount=3000, lbc=3, fbt="09:40:00"),
        dict(
            key="600002", name="乙", change=10.0, amount=2000, lbc=3, fbt="09:31:00"
        ),  # earlier seal -> 龙头
        dict(
            key="600003", name="丙", change=2.0, amount=9000, lbc=None, fbt=None
        ),  # largest rising -> 中军
        dict(key="600004", name="丁", change=6.5, amount=1500, lbc=None, fbt=None),  # >=5% -> 跟风
        dict(
            key="600005", name="戊", change=-1.2, amount=1000, lbc=None, fbt=None
        ),  # board >1%, stock <0 -> 掉队
    ]
    tagged = {r["key"]: r for r in assign_member_roles(members, board_avg_change=2.5)}
    assert tagged["600002"]["role"] == "龙头"
    assert tagged["600003"]["role"] == "中军"
    assert tagged["600001"]["role"] == "跟风"
    assert tagged["600004"]["role"] == "跟风"
    assert tagged["600005"]["role"] == "掉队"

    # Without any limit-up stocks, nobody is labeled 龙头
    no_zt = assign_member_roles(
        [dict(key="600010", name="己", change=3.0, amount=500, lbc=None, fbt=None)], 1.0
    )
    assert no_zt[0]["role"] == "中军"


def test_feed_pools_and_board_listing(monkeypatch):
    now = datetime(2026, 12, 10, 16, 0, tzinfo=SHANGHAI)
    feed = HeatFeed(now)

    def reply(url, params=None, body=None):
        if "getTopicZTPool" in url:
            return {
                "tc": 1,
                "pool": [{"c": "600001", "lbc": 2, "fbt": 93105, "lbt": 93500, "zbc": 1}],
            }
        if "getTopicZBPool" in url:
            return {"tc": 1, "pool": [{"c": "600003", "fbt": 100230, "zbc": 2}]}
        if "getYesterdayZTPool" in url:
            return {"tc": 0, "pool": []}
        if "clist" in url:
            return {
                "total": 1,
                "diff": [
                    {
                        "f12": "BK0001",
                        "f14": "半导体",
                        "f3": 2.5,
                        "f6": 1e10,
                        "f8": 3.4,
                        "f104": 40,
                        "f105": 10,
                        "f128": "龙头股",
                        "f140": "600001",
                        "f136": 10.0,
                    }
                ],
            }
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr(feed, "request", reply)
    up, meta = feed.zt_detail()
    assert up == {"600001": 2}
    assert {k: meta["600001"][k] for k in ("lbc", "fbt", "lbt", "zbc")} == {
        "lbc": 2,
        "fbt": "09:31:05",
        "lbt": "09:35:00",
        "zbc": 1,
    }
    assert meta["600001"]["open_count"] == 1 and meta["600001"]["reason"] is None
    zb = feed.zb_pool()
    assert zb["600003"]["fbt"] == "10:02:30" and zb["600003"]["zbc"] == 2
    assert zb["600003"]["open_count"] == 2
    assert feed.yesterday_zt_pool() == {}
    boards = feed.board_listing("concept")
    assert (
        boards[0]["code"] == "BK0001"
        and boards[0]["adv"] == 40
        and boards[0]["leader_name"] == "龙头股"
    )

    # Duplicate code in pool rejected
    monkeypatch.setattr(
        feed,
        "request",
        lambda *a, **kw: {"tc": 2, "pool": [{"c": "600001"}, {"c": "600001"}]},
    )
    with pytest.raises(FeedError, match="重复"):
        feed.zb_pool()


def test_v2_apis_store_fallback_and_demo(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    store = HeatStore(settings.cache_dir)
    store.save(_make_v2_snapshot("2026-12-10", benchmark=0.5, extra_boost=0.0))
    store.save(_make_v2_snapshot("2026-12-11", benchmark=0.2, extra_boost=0.5))
    store.save(_make_v2_snapshot("2026-12-14", benchmark=0.1, extra_boost=1.2))
    monkeypatch.setattr(HeatFeed, "request", lambda *a, **kw: pytest.fail("read started network"))

    with TestClient(create_app(settings)) as client:
        # Concepts with stat=False hides 昨日涨停
        res = client.get("/api/v1/market-heat/boards?day=2026-12-14&kind=concept&sort=hot").json()
        assert res["stat_hidden"] == 1
        assert all(r["name"] != "昨日涨停" for r in res["items"])
        res_stat = client.get(
            "/api/v1/market-heat/boards?day=2026-12-14&kind=concept&sort=hot&stat=true"
        ).json()
        assert any(r["name"] == "昨日涨停" for r in res_stat["items"])

        # Cold excludes BK0003 (count=5 < 10)
        cold = client.get("/api/v1/market-heat/boards?day=2026-12-14&kind=concept&sort=cold").json()
        assert all(r["code"] != "BK0003" for r in cold["items"])
        assert cold["items"][0]["code"] == "BK0002"

        # Rising / falling populated on day 3 (2 prior days exist)
        rising = client.get(
            "/api/v1/market-heat/boards?day=2026-12-14&kind=concept&sort=rising"
        ).json()
        assert rising["items"] and rising["items"][0]["delta5"] is not None

        # Members include enriched role & limit fields, including extra concept BK0002
        members = client.get("/api/v1/market-heat/members?day=2026-12-14&key=BK0001").json()
        by_code = {m["key"]: m for m in members}
        assert by_code["600001"]["limit_status"] == "limit_up"
        assert by_code["600001"]["fbt"] == "09:32:00"
        assert by_code["600001"]["role"] == "龙头"
        assert by_code["600003"]["limit_status"] == "broken"
        extra_members = client.get("/api/v1/market-heat/members?day=2026-12-14&key=BK0002").json()
        assert len(extra_members) == 3

        # Sentiment & history
        sent = client.get("/api/v1/market-sentiment?day=2026-12-14").json()
        assert sent["weight"] == 100 and sent["score"] is not None
        assert sent["zb_count"] == 1 and sent["max_lbc"] == 3
        hist = client.get("/api/v1/market-sentiment/history?day=2026-12-14&days=30").json()["items"]
        assert len(hist) == 3

        # Demo mode exposes all new routes and hides statistical concepts
        demo_boards = client.get("/api/v1/market-heat/boards?demo=true").json()
        assert demo_boards["stat_hidden"] == 2
        assert client.get("/api/v1/market-sentiment?demo=true").json()["score"] is not None
        assert (
            len(client.get("/api/v1/market-sentiment/history?demo=true&days=30").json()["items"])
            > 10
        )

        # Simulate older v1-only snapshot date -> graceful fallback without fabricating fields
        store.boards.path("2026-12-10").unlink()
        store.sentiment.path("2026-12-10").unlink()
        fb_boards = client.get("/api/v1/market-heat/boards?day=2026-12-10").json()
        assert fb_boards["meta"]["version"] == "v1-fallback"
        assert any("旧版" in w for w in fb_boards["warnings"])
        fb_sent = client.get("/api/v1/market-sentiment?day=2026-12-10").json()
        assert fb_sent["meta"]["version"] == "v1-fallback"
        assert fb_sent["zb_count"] is None and fb_sent["yesterday_zt_change"] is None


def test_new_endpoints_require_auth(tmp_path):
    from test_platform_operations import _settings as authenticated

    settings = authenticated(
        tmp_path, web_password="test-password", web_session_secret="test-secret"
    )
    with TestClient(create_app(settings)) as c:
        for route in (
            "/api/v1/market-heat/boards",
            "/api/v1/market-sentiment",
            "/api/v1/market-sentiment/history",
            "/api/v1/market-attention/boards",
        ):
            assert c.get(route).status_code == 401
