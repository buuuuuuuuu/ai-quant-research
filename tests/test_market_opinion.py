import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_daily_schedule import _make_database
from test_market_sentiment import _make_v2_snapshot
from test_web_workbench import _settings

from ai_quant_assistant.api.app import create_app
from ai_quant_assistant.providers import market_opinion as op
from ai_quant_assistant.providers.market_heat import SHANGHAI, FeedError
from ai_quant_assistant.storage.daily_schedule import DailySyncScheduleService, normalize_targets
from ai_quant_assistant.storage.market_heat import HeatStore
from ai_quant_assistant.storage.task_repository import OperationTaskRepository

DAY = "2026-12-18"
STAMP = datetime(2026, 12, 18, 15, 30, tzinfo=SHANGHAI)


def vote(up="6200", down="3800"):
    rows = [
        dict(type="week", voteUp="999", voteDown="0"),
        dict(type="day", voteUp=up, voteDown=down, voteUpRate="50%"),
    ]
    return dict(
        ResultCode=0,
        Result=dict(
            voteUp="99万",
            voteRecords=dict(
                code="000001", market="ab", finance_type="index", selectType="day", voteRes=rows
            ),
        ),
    )


def forum(code):
    row = dict(
        stockbar_code=code,
        post_type=0,
        post_top_status=0,
        post_id=1,
        post_title="看涨",
        post_click_count=100,
        post_comment_count=9,
        user_nickname="private",
        post_publish_time=DAY + " 14:02:12",
    )
    items = [
        {},
        row,
        row,
        dict(row, post_id=2, post_title="看跌"),
        dict(row, post_id=3, post_title="看涨吗？"),
        dict(row, post_id=4, post_type=20),
        dict(row, post_id=5, stockbar_code="other"),
        dict(row, post_id=6, post_top_status=1),
        dict(row, post_id=7, post_publish_time="2026-12-17 15:00:00"),
    ]
    return (
        "var article_list = "
        + json.dumps(dict(bar_code=code, rc=1, re=items, time=STAMP.isoformat()))
        + ";"
    )


def test_daily_vote_ignores_lifetime_week_and_zero_default():
    assert op.parse_vote(vote()) == dict(up=6200, down=3800, total=10000, up_pct=62)
    assert op.parse_vote(vote("0", "0"))["up_pct"] is None
    wrong = vote()
    wrong["Result"]["voteRecords"]["finance_type"] = "stock"
    with pytest.raises(FeedError):
        op.parse_vote(wrong)
    for value in ("-1", "--", "1万", True):
        with pytest.raises(FeedError):
            op.parse_vote(vote(value))
    duplicate = vote()
    duplicate["Result"]["voteRecords"]["voteRes"] *= 2
    with pytest.raises(FeedError):
        op.parse_vote(duplicate)


def test_forum_day_scope_unique_and_anonymous():
    result = op.parse_forum(forum("600001"), "600001", DAY)
    assert result == dict(posts=3, reads=300, comments=27, bullish=1, bearish=1, neutral=1)
    for title in ("不看好也不看跌", "看涨还是看跌", "利好？"):
        assert op.classify(title) == "neutral"
    with pytest.raises(FeedError):
        op.parse_forum(forum("600002"), "600001", DAY)
    with pytest.raises(FeedError):
        op.parse_forum(forum("600001"), "600001", "2026-12-19")
    with pytest.raises(FeedError):
        op.parse_forum("no list", "600001", DAY)


def test_opinion_requires_opt_in_and_only_retries_missing(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    store = HeatStore(settings.cache_dir)
    store.save(_make_v2_snapshot(DAY))
    before = store.sentiment.path(DAY).read_bytes()
    calls = []
    waits = []
    monkeypatch.setattr(op, "sleep", waits.append)
    monkeypatch.setattr(op, "now", lambda: STAMP)
    monkeypatch.setattr(HeatStore, "refresh", lambda self, report: DAY)

    def fetch(url, timeout, params=None):
        calls.append(url)
        if url == op.VOTE:
            assert params["method"] == "query" and params["select_type"] == "day"
            return SimpleNamespace(json=vote)
        if url == op.FORUM.format("600005") and calls.count(url) == 1:
            raise FeedError("HTTP 429")
        return SimpleNamespace(text=forum(url.split(",")[1][:6]))

    monkeypatch.setattr(op, "fetch", fetch)
    with TestClient(create_app(settings)) as c:
        api = "/api/v1/market-heat/"
        sentiment = "/api/v1/market-sentiment"
        assert c.get(sentiment).json()["vote"]["status"] == "unavailable"
        assert c.get(sentiment + "?demo=true").json()["forum"]["posts"] > 0
        assert c.post(api + "refresh", json={"confirm": True, "vote": 1}).status_code == 422
        assert c.post(api + "refresh", json={"confirm": False, "forum": True}).status_code == 422
        assert c.post(api + "refresh", json={"confirm": True}).status_code == 202
        assert not calls
        body = dict(confirm=True, vote=True, forum=True)
        assert c.post(api + "refresh", json=body).status_code == 202
        assert c.get(api + "status").json()["opinions"] == dict(vote="ready", forum="partial")
        info = c.get(sentiment).json()
        assert info["vote"]["up_pct"] == 62 and info["forum"]["count"] == 1
        assert "samples" not in info["forum"]
        c.post(api + "refresh", json=body)
        complete = c.get(sentiment).json()["forum"]
        assert complete["status"] == "ready" and complete["count"] == complete["target"]
        assert complete["posts"] == 3 * complete["count"]
        n = len(calls)
        c.post(api + "refresh", json=body)
        assert len(calls) == n
        assert calls.count(op.VOTE) == calls.count(op.FORUM.format("600001")) == 1
        assert calls.count(op.FORUM.format("600005")) == 2
        assert waits == [1] * (n - 1)
    assert before == store.sentiment.path(DAY).read_bytes()
    assert "private" not in json.dumps(store.opinion(DAY, "forum"))


def test_vote_failure_preserves_snapshot_and_cross_day_refuses_publish(tmp_path, monkeypatch):
    store = HeatStore(tmp_path)
    store.save(_make_v2_snapshot(DAY))
    monkeypatch.setattr(op, "now", lambda: STAMP)

    def fail():
        raise FeedError("HTTP 503")

    monkeypatch.setattr(op, "collect_vote", fail)
    old = store.collect_opinion(DAY, "vote", lambda _: None)
    assert old["status"] == "failed" and "total" not in old
    times = iter([STAMP, STAMP + timedelta(days=1)])
    monkeypatch.setattr(op, "now", lambda: next(times))
    monkeypatch.setattr(op, "collect_vote", lambda: op.vote_counts(2, 0))
    with pytest.raises(FeedError, match="跨日"):
        store.collect_opinion(DAY, "vote", lambda _: None)
    assert store.opinion(DAY, "vote") == old


def test_schedule_opinion_requires_heat_and_isolates_optional_failure(tmp_path):
    with pytest.raises(ValueError, match="市场热度快照"):
        normalize_targets(["market_forum"], enabled=True)
    db = _make_database(tmp_path)
    calls = []

    def collect(day, kind, report):
        calls.append((day, kind))
        return {"status": "failed", "error": "未采集"} if kind == "vote" else {"status": "ready"}

    service = DailySyncScheduleService(
        database=db,
        tasks=OperationTaskRepository(db),
        heat_store=SimpleNamespace(refresh=lambda report: DAY, collect_opinion=collect),
    )
    service.update(
        enabled=True,
        run_time="15:30",
        cadence="every_day",
        targets=["market_vote", "market_forum", "market_heat"],
        confirm=True,
        actor="admin",
        now=STAMP - timedelta(hours=1),
    )
    task = service.tick(now=STAMP)
    result = service.run(task["task"]["task_id"])["result"]
    assert result["status"] == "partial" and result["failed_targets"] == ["market_vote"]
    assert calls == [(DAY, "vote"), (DAY, "forum")]
