from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from test_market_sentiment import _make_v2_snapshot
from test_web_workbench import _settings

from ai_quant_assistant.api.app import create_app
from ai_quant_assistant.providers.market_attention import BAIDU, SURGE, XQ, AttentionFeed
from ai_quant_assistant.providers.market_heat import SHANGHAI, FeedError, HeatFeed
from ai_quant_assistant.research.market_attention import (
    METRICS,
    calculate_attention,
    score_attention,
    turnover,
)
from ai_quant_assistant.storage.market_heat import HeatStore


def raw(value):
    return {key: value for key, _, _ in METRICS}


def test_percentile_uses_previous_sixty_strictly_and_requires_twenty():
    past = [dict(raw=raw(i)) for i in range(61)]
    result = score_attention(raw(46), past, 72.5)
    assert result["score"] == 75
    assert result["quadrant"] == "亢奋"
    assert [p["points"] for p in result["parts"]] == [26.25, 15, 11.25, 11.25, 11.25]
    assert score_attention(raw(46), past[:19], 72)["score"] is None
    assert score_attention(raw(10), past[:20], 49)["quadrant"] == "恐慌 / 分歧"
    assert score_attention(raw(0), past[:20], 50)["quadrant"] == "温和上行"
    assert score_attention(raw(0), past[:20], 49)["quadrant"] == "冰点"
    assert score_attention(raw(0), past, None)["quadrant"] is None
    assert (
        score_attention(dict(raw(10), search=None, popular=None, turnover=None), past, 50)["score"]
        is None
    )
    past[0]["raw"]["tweet7d"] = None
    limited = score_attention(raw(10), past[:20], 50)
    assert limited["weight"] == 65 and limited["score"] == 50
    assert limited["parts"][0]["reason"] == "已积累 19/20 次"
    assert limited["parts"][0]["points"] is None


def test_board_shares_and_missing_leaderboards():
    stocks = [
        dict(key="1", kind="stock", change=2, amount=3, float_cap=300),
        dict(key="2", kind="stock", change=0, amount=97, float_cap=9700),
    ]
    assert turnover({r["key"]: r for r in stocks}) == 1
    assert turnover({"1": stocks[0], "2": {}}) is None
    group = dict(key="A", name="电子", kind="industry", members=["1"])
    feeds = dict(tweet7d={"1": 6, "2": 94}, surge={"2": 1})
    sent = dict(score=50, ranks={"1": 1, "2": 2})
    past = [dict(raw=raw(1), shares={"A": 0.03})] * 5
    summary, shares, boards = calculate_attention(stocks, [group], feeds, sent, past)
    assert summary["raw"]["popular"] == 50 and shares["A"] == 0.06
    assert boards[0]["excess"] == boards[0]["warming"] == 2
    assert boards[0]["popular"] == 1 and boards[0]["surge"] == 0 and boards[0]["search"] is None
    assert calculate_attention(stocks, [group], feeds, sent, past[:4])[2][0]["warming"] is None
    assert calculate_attention(stocks, [group], {}, sent, past)[2][0]["share"] is None


def test_independent_sources_and_validation(monkeypatch):
    day = datetime.now(SHANGHAI).date().isoformat()
    feed = AttentionFeed(day)

    def request(url, params):
        if url == XQ:
            return {
                "data": {
                    "count": 400,
                    "list": [
                        dict(symbol=f"SH{i:06}", tweet7d=200 - i, follow7d=5 - i)
                        for i in range(200)
                    ],
                }
            }
        if url == BAIDU:
            return {"Result": {"list": {"body": [dict(market="ab", code="600001", heat=10)] * 12}}}
        if url == SURGE:
            return {"data": [dict(sc=f"SZ{i:06}", hrcrk=101 - i, rk=i) for i in range(1, 101)]}
        return {
            "result": {
                "count": 1,
                "data": [dict(TRADE_DATE="2000-01-01", FOCUS=77, SECURITY_CODE="600001")],
            }
        }

    monkeypatch.setattr(feed, "request", request)
    data, sources, warnings = feed.collect(lambda msg: None)
    assert data["surge"]["000001"] == 100
    assert len(data["tweet7d"]) == 200 and data["follow7d"]["000199"] == -194
    assert len(warnings) == 2 and sum(s["count"] is None for s in sources) == 2
    assert "focus" not in data and "search" not in data
    with pytest.raises(FeedError, match="跨日"):
        AttentionFeed("2000-01-01").collect(lambda msg: None)
    monkeypatch.setattr(feed, "request", lambda *_: {"data": []})
    with pytest.raises(FeedError, match="不完整"):
        feed.surge()


@pytest.mark.parametrize("bad", ["count", "duplicate", "truncated"])
def test_focus_rejects_bad_pages(monkeypatch, bad):
    feed = AttentionFeed("2026-12-18")

    def request(url, params):
        first = params["pageNumber"] == 1
        codes = (
            range(500)
            if first
            else ([] if bad == "truncated" else [0 if bad == "duplicate" else 500])
        )
        return {
            "result": {
                "count": 502 if bad == "count" and not first else 501,
                "data": [
                    dict(TRADE_DATE=feed.day, FOCUS=65, SECURITY_CODE=f"{i:06}") for i in codes
                ],
            }
        }

    monkeypatch.setattr(feed, "request", request)
    with pytest.raises(FeedError):
        feed.focus()


def test_retry_keeps_published_sources_and_real_api(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    store = HeatStore(settings.cache_dir)
    day = datetime.now(SHANGHAI).date().isoformat()
    snapshot = _make_v2_snapshot(day)
    store.save(snapshot)
    original = store.path(day).read_bytes()
    calls = []

    def collect(self, report, existing):
        calls.append(set(existing))
        keys = ["tweet7d"] if not existing else ["surge", "search", "focus", "follow7d"]
        return ({k: {"600001": len(calls)} for k in keys}, [dict(key=k, count=1) for k in keys], [])

    monkeypatch.setattr(AttentionFeed, "collect", collect)
    monkeypatch.setattr(
        HeatFeed, "fetch", lambda *args, **kwargs: pytest.fail("duplicate quote request")
    )
    store.refresh(lambda msg: None)
    target = store.attention.path(day)
    saved = target.read_bytes()
    with monkeypatch.context() as patch:

        def fail(*args, **kwargs):
            raise OSError("out of space")

        patch.setattr("ai_quant_assistant.storage.market_heat.pq.write_table", fail)
        assert store.refresh(lambda msg: None) == day
        assert target.read_bytes() == saved
    store.refresh(lambda msg: None)
    store.refresh(lambda msg: None)
    assert calls == [set(), {"tweet7d"}, {"tweet7d"}]
    assert store.path(day).read_bytes() == original
    with TestClient(create_app(settings)) as client:
        info = client.get("/api/v1/market-sentiment").json()["enthusiasm"]
        assert info["score"] is None and info["raw"]["tweet7d"] == 1
        assert info["parts"][0]["samples"] == 0
        rows = client.get("/api/v1/market-attention/boards").json()["items"]
        assert "BK0002" in {r["key"] for r in rows}
        member = client.get(f"/api/v1/market-heat/members?day={day}&key=BK0001").json()[0]
        assert member["attention"]["tweet7d"] == 1 and member["attention"]["focus"] == 3


def test_demo_history_and_board_sort_are_offline(tmp_path, monkeypatch):
    monkeypatch.setattr(AttentionFeed, "request", lambda *_: pytest.fail("unexpected network"))
    with TestClient(create_app(_settings(tmp_path))) as client:
        score = client.get("/api/v1/market-sentiment?demo=true").json()["enthusiasm"]
        history = client.get("/api/v1/market-sentiment/history?demo=true&days=180").json()["items"]
        assert all(r["enthusiasm"] is None for r in history[:20])
        assert history[20]["enthusiasm"] is not None
        assert history[-1]["enthusiasm"] == score["score"] and score["quadrant"]
        api = "/api/v1/market-attention/boards"
        rows = client.get(api + "?demo=true&sort=warming").json()["items"]
        assert rows[0]["warming"] > rows[-1]["warming"]
        assert client.get(api + "?demo=true&sort=invalid").status_code == 422
        assert client.get(api).status_code == 404
