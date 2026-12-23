import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_market_heat import sample
from test_market_opinion import DAY, STAMP, forum, vote
from test_platform_operations import _settings as authenticated
from test_web_workbench import _settings

from ai_quant_assistant.api.app import create_app
from ai_quant_assistant.providers import market_opinion as op
from ai_quant_assistant.providers.market_attention import XQ, AttentionFeed
from ai_quant_assistant.providers.market_heat import FeedError
from ai_quant_assistant.storage.live_opinion import LiveOpinionStore
from ai_quant_assistant.storage.market_heat import HeatStore

SAT = STAMP + timedelta(days=1, hours=-5)
TODAY = SAT.date().isoformat()
API = "/api/v1/market-heat"
LIVE = API + "/opinion"
POST = LIVE + "/refresh"
ALL = dict(confirm=True, vote=True, forum=True, snowball=True)


@pytest.fixture
def weekend(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    heat = HeatStore(settings.cache_dir)
    calls = []
    monkeypatch.setattr(op, "now", lambda: SAT)
    monkeypatch.setattr(op, "sleep", lambda _: None)
    monkeypatch.setattr(HeatStore, "refresh", lambda *_: pytest.fail("must not fetch closing feed"))

    def fetch(url, timeout, params=None):
        calls.append(url)
        if url == op.VOTE:
            return SimpleNamespace(json=vote)
        return SimpleNamespace(text=forum(url.split(",")[1][:6]).replace(DAY, TODAY))

    def ranking(self, url, params):
        calls.append(url)
        assert url == XQ and params["order_by"] == "tweet7d"
        items = [dict(symbol=f"SH{600000 + i}", tweet7d=200 - i) for i in range(200)]
        return {"data": dict(count=200, list=items)}

    monkeypatch.setattr(op, "fetch", fetch)
    monkeypatch.setattr(AttentionFeed, "request", ranking)
    with TestClient(create_app(settings)) as c:
        yield c, heat, calls


def test_read_only_and_explicit_selection(weekend):
    c, heat, calls = weekend
    assert "更新舆情" in c.get("/market/heat").text
    assert "heat-live-toggle" not in c.get("/market/heat?demo=true").text
    assert c.get(LIVE).json() == dict(day=TODAY, today=TODAY, dates=[], sources={})
    for body in [
        dict(confirm=True),
        dict(confirm=False, vote=True),
        dict(confirm=1, vote=True),
        dict(confirm=True, snowball=1),
        dict(confirm=True, forum=True, day=DAY),
    ]:
        assert c.post(POST, json=body).status_code == 422
    assert c.post(POST + "?demo=true", json=ALL).status_code == 422
    assert not calls and not LiveOpinionStore(heat).root.exists()
    assert c.post(POST, json=dict(confirm=True, snowball=True)).status_code == 202
    assert calls == [XQ]
    assert list(c.get(LIVE).json()["sources"]) == ["snowball"]


def test_weekend_without_close_still_collects_two_sources(weekend):
    c, heat, calls = weekend
    assert c.post(POST, json=ALL).status_code == 202
    status = c.get(API + "/status").json()
    assert status["mode"] == "opinion" and status["state"] == "done"
    assert status["opinions"] == dict(vote="ready", snowball="ready", forum="failed")
    record = c.get(LIVE).json()
    assert record["dates"] == [TODAY]
    data = record["sources"]
    assert data["vote"]["up_pct"] == 62
    assert data["snowball"]["discussions"] == 20100
    assert data["forum"]["status"] == "failed" and "posts" not in data["forum"]
    assert calls == [op.VOTE, XQ] and not heat.dates()
    assert c.get(API).json() == {"dates": []}
    assert c.get("/api/v1/research/market-sentiment").json()["snapshots"] == 0


@pytest.mark.parametrize("legacy", [False, True])
def test_weekend_sample_uses_prior_close_without_mutating_it(weekend, legacy):
    c, heat, calls = weekend
    snapshot = sample(DAY)
    if legacy:
        snapshot.update(concepts={}, ranks={})
    heat.save(snapshot)
    if legacy:
        heat.sentiment.path(DAY).unlink()
    before = heat.path(DAY).read_bytes()
    c.post(POST, json=dict(confirm=True, forum=True))
    result = c.get(LIVE).json()["sources"]["forum"]
    assert result["snapshot_day"] == DAY
    assert ("成交额" in result["method"]) == legacy
    assert result["observed"] == SAT.isoformat()
    assert result["posts"] == 3 * len(calls) and result["posts"] > 0
    assert "samples" not in result and "private" not in json.dumps(result)
    assert heat.path(DAY).read_bytes() == before and heat.dates() == [DAY]
    assert c.get(LIVE + "?day=" + DAY).json()["sources"] == {}
    assert c.get("/api/v1/market-sentiment").json()["forum"]["status"] == "unavailable"


def test_repeat_refresh_failure_retains_success_and_keeps_dates_separate(weekend, monkeypatch):
    c, heat, calls = weekend
    payload = dict(confirm=True, vote=True)
    c.post(POST, json=payload)
    monkeypatch.setattr(op, "collect_vote", lambda: op.vote_counts(0, 0))
    c.post(POST, json=payload)
    row = c.get(LIVE).json()["sources"]["vote"]
    assert row["total"] == 0 and row["up_pct"] is None

    def fail():
        raise FeedError("HTTP 429")

    monkeypatch.setattr(op, "collect_vote", fail)
    monkeypatch.setattr(op, "now", lambda: SAT + timedelta(hours=1))
    c.post(POST, json=payload)
    assert c.get(API + "/status").json()["state"] == "error"
    saved = c.get(LIVE).json()["sources"]["vote"]
    assert saved["last_error"] == "HTTP 429" and saved["observed"] == row["observed"]
    monkeypatch.setattr(op, "now", lambda: SAT + timedelta(days=1))
    c.post(POST, json=payload)
    current = c.get(LIVE).json()
    assert current["sources"]["vote"]["status"] == "failed"
    assert current["dates"] == [TODAY, "2026-12-20"]
    assert c.get(LIVE + "?day=" + TODAY).json()["sources"]["vote"] == saved


def test_cross_day_does_not_publish(weekend, monkeypatch):
    c, heat, calls = weekend

    def cross_day():
        monkeypatch.setattr(op, "now", lambda: SAT + timedelta(days=1))
        return op.vote_counts(2, 1)

    monkeypatch.setattr(op, "collect_vote", cross_day)
    c.post(POST, json=ALL)
    assert "跨日" in c.get(API + "/status").json()["message"]
    assert c.get(LIVE).json()["dates"] == [] and not calls


def test_live_auth(tmp_path):
    settings = authenticated(
        tmp_path, web_password="test-password", web_session_secret="test-secret"
    )
    with TestClient(create_app(settings)) as c:
        assert c.get(LIVE).status_code == 401
        assert c.post(POST, json=ALL).status_code == 401


def test_same_day_partial_refresh_does_not_mix_counts_or_replace_complete(weekend, monkeypatch):
    c, heat, _ = weekend
    heat.save(sample(DAY))
    payload = dict(confirm=True, forum=True)
    c.post(POST, json=payload)
    previous = c.get(LIVE).json()["sources"]["forum"]
    assert previous["status"] == "ready" and previous["count"] == 2

    def partial(day, codes, saved, report):
        assert day == TODAY and not saved
        return dict(count=1, target=2, posts=999, error="HTTP 429", samples={"600001": {}})

    monkeypatch.setattr(op, "collect_forum", partial)
    c.post(POST, json=payload)
    assert c.get(API + "/status").json()["opinions"] == {"forum": "partial"}
    latest = c.get(LIVE).json()["sources"]["forum"]
    assert latest["posts"] == previous["posts"] and latest["last_error"] == "HTTP 429"
    assert "samples" not in latest


def test_forum_uses_beijing_day_for_aware_post_times():
    raw = forum("600001").replace(DAY + " 14:02:12", "2026-12-17T17:04:00+00:00")
    assert op.parse_forum(raw, "600001", DAY)["posts"] == 3
    raw = raw.replace("2026-12-17T17:04:00+00:00", "2026-12-18T17:04:00+00:00")
    assert op.parse_forum(raw, "600001", DAY)["posts"] == 0
