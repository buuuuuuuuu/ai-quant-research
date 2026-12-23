"""Topic rules, privacy, dated collection, and forward study boundaries."""

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_market_opinion import DAY, STAMP, forum
from test_sentiment_study import API, DAYS, SESSIONS
from test_web_workbench import _settings

from ai_quant_assistant.api.app import create_app
from ai_quant_assistant.providers import market_opinion as op
from ai_quant_assistant.research import investor_topics as topics
from ai_quant_assistant.research.investor_behavior import topic_history
from ai_quant_assistant.storage.live_opinion import LiveOpinionStore
from ai_quant_assistant.storage.market_heat import HeatStore, _atomic_write

BEHAVIOR = "/api/v1/market-heat/behavior"


def sample(day, **hits):
    data = topics.empty_counts()
    data.update(titles=100, bars=5)
    data["hits"].update(novice=4, veteran=6, frenzy=7, panic=3)
    data["hits"].update(hits)
    return dict(
        day=day,
        status="ready",
        observed=day + "T15:32:00+08:00",
        target=6,
        count=6,
        posts=100,
        bullish=10,
        bearish=20,
        neutral=70,
        topics=data,
    )


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("家庭理财和孩子学费，奶粉钱", {"family"}),
        ("新手小白怎么开户？", {"novice"}),
        ("复盘市盈率、持仓和仓位管理", {"veteran"}),
        ("小白借钱买股，梭哈！", {"novice", "frenzy"}),
        ("ＡＬＬ ＩＮ!", {"frenzy"}),
        ("割肉清仓退出股市", {"panic"}),
        ("复盘，不要追高", {"veteran"}),
        ("清仓吗？", set()),
        ("加杠杆还是割肉", set()),
        ("别梭哈", set()),
        ("宝妈和老鸟聊日常", set()),
        ("calling", set()),
    ],
)
def test_one_match_per_topic(title, expected):
    data = topics.empty_counts()
    topics.count_title(data, "  ")
    topics.count_title(data, title)
    assert data["titles"] == 1
    assert data["hits"] == {k: int(k in expected) for k in topics.TOPICS}


def test_retry_preserves_aggregate_only(monkeypatch):
    monkeypatch.setattr(op, "now", lambda: STAMP)
    monkeypatch.setattr(op, "sleep", lambda _: None)
    codes = ["600001", "600002", "600003"]
    calls = []

    def fetch(url, timeout):
        code = url.split(",")[1][:6]
        calls.append(code)
        if code == codes[-1] and calls.count(code) == 1:
            raise op.FeedError("HTTP 429")
        raw = forum(code).replace(json.dumps("看涨"), json.dumps("新手小白满仓 private"))
        return SimpleNamespace(text=raw)

    monkeypatch.setattr(op, "fetch", fetch)
    first = op.collect_forum(DAY, codes, {}, lambda _: None)
    assert first["count"] == 2 and first["error"]
    final = op.collect_forum(DAY, codes, first["samples"], lambda _: None)
    assert calls == codes + [codes[-1]]
    assert final["topics"]["titles"] == 9 and final["topics"]["bars"] == 3
    assert final["topics"]["hits"]["novice"] == final["topics"]["hits"]["frenzy"] == 3
    payload = json.dumps(final, ensure_ascii=False)
    assert all(
        field not in payload for field in ("新手", "private", "post_title", "post_id", "nickname")
    )
    final["samples"][codes[0]].pop("topics")
    assert topics.combine(final["samples"]) is None


@pytest.mark.parametrize(
    "case",
    [
        "version",
        "count",
        "bool",
        "conflict",
        "sparse",
        "small",
        "legacy",
        "partial",
        "time",
        "future",
    ],
)
def test_bad_coverage_is_not_zero(case):
    row = sample(DAY)
    data = row["topics"]
    if case == "version":
        data["version"] = "future"
    elif case == "count":
        data["hits"]["novice"] = 101
    elif case == "bool":
        data["hits"]["novice"] = True
    elif case == "conflict":
        data["hits"]["panic"] = 96
    elif case == "sparse":
        data["bars"] = 2
    elif case == "small":
        data["titles"] = 29
    elif case == "legacy":
        del row["topics"]
    elif case == "partial":
        row["status"] = "partial"
    elif case == "time":
        row["observed"] = DAY + "T14:59:00+08:00"
        assert topic_history({DAY: row}, close=False)[DAY]["scores"]["family"] == 0
    else:
        row["day"] = "2099-01-01"
    result = topic_history({DAY: row}, close=True)[DAY]
    assert result["reason"] and "scores" not in result and "groups" not in result


def test_comparison_has_no_lookahead_and_stops_at_gaps():
    rows = {d: sample(d) for d in DAYS[:8]}
    day = DAYS[5]
    rows[day] = sample(day, novice=5, veteran=5, frenzy=6, panic=4)
    original = topic_history(rows, close=True)
    assert "groups" not in original[DAYS[4]]
    assert original[day]["groups"] == dict(experience="小白升 · 老鸟降", emotion="狂热降 · 恐慌升")
    assert original[day]["baseline"]["novice"] == 4 and original[day]["delta"]["novice"] == 1
    assert original[DAYS[6]]["groups"]["experience"] == topics.NO_DIVERGENCE
    rows[DAYS[-1]] = sample(DAYS[-1], novice=99)
    assert topic_history(rows, close=True)[day] == original[day]
    rows[DAYS[3]] = None
    assert topic_history(rows, close=True)[day]["comparable"] == 4
    assert "groups" not in topic_history(rows, close=True)[day]


def test_end_to_end_archived_cutoff_live_isolation_and_research(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    heat = HeatStore(settings.cache_dir)
    live = LiveOpinionStore(heat)
    app = create_app(settings)
    db = app.state.database
    db.initialize()
    with db.connect() as conn:
        conn.executemany(
            "INSERT INTO trading_calendar VALUES ('SSE', ?, true, ?, ?, ?, 'test', 'batch')",
            [(s.day, s.previous, s.following, s.number) for s in SESSIONS],
        )
    monkeypatch.setattr(op, "fetch", lambda *_: pytest.fail("network"))
    for i, day in enumerate(DAYS[:67]):
        record = sample(day, novice=6, veteran=4) if i == 5 else sample(day)
        meta = dict(
            date=day, observed=record["observed"], benchmark=10 if i == 5 else 2 if i == 6 else 0
        )
        _atomic_write(heat.root, heat.path(day), [dict(day=day)], b"heat", meta)
        folder = settings.cache_dir / "market-opinion-v1" / "forum"
        _atomic_write(folder, folder / heat.path(day).name, [dict(day=day)], b"opinion", record)
    _atomic_write(
        live.root,
        live.path(day),
        [dict(day=day)],
        b"live",
        dict(day=day, sources=dict(forum=sample(day, novice=95))),
    )
    with TestClient(app) as c:
        live_rows = c.get(BEHAVIOR).json()["rows"]
        assert len(live_rows) == 1 and live_rows[0]["topics"]["scores"]["novice"] == 95
        assert c.get(BEHAVIOR + "?mode=close").json()["rows"][-1]["topics"]["scores"]["novice"] == 4
        url = API + "?dimension=experience&horizon=1"
        below = c.get(url + "&as_of=" + DAYS[63]).json()
        assert below["verified"] == 59 and "groups" not in below
        result = c.get(url + "&as_of=" + DAYS[64]).json()
        assert result["verified"] == 60 and result["counts"] == dict(
            missing_score=5, pending=1, ok=59
        )
        assert result["groups"][0]["mean"] == 2
        assert result["rows"][-6]["changes"] == [2, -2]
        single = c.get(API + "?dimension=novice&horizon=5").json()
        assert single["rows"][0]["score"] == 4 and single["rows"][0]["hits"] == 4
        assert single["rows"][0]["group"] == "3 至不足 5"
        (folder / heat.path(DAYS[10]).name).write_bytes(b"broken")
        assert c.get(url).json()["verified"] == 56


def test_demo_all_dimensions_and_no_persistence(tmp_path):
    settings = _settings(tmp_path)
    with TestClient(create_app(settings)) as c:
        assert "家庭理财" in c.get("/market/heat/behavior?demo=true").text
        rows = c.get(BEHAVIOR + "?demo=true").json()["rows"]
        assert len(rows) == 90 and rows[-1]["topics"]["coverage"] == "较多"
        for key in [*topics.TOPICS, *topics.PAIRS]:
            data = c.get(API + f"?dimension={key}&demo=true&horizon=5").json()
            assert data["status"] == "ready" and data["overall"]["count"] == data["verified"] - 5
            daily = data["rows"][0]
            if key in topics.PAIRS:
                assert daily["group"] == rows[-1]["topics"]["groups"][key]
            else:
                assert daily["score"] == rows[-1]["topics"]["scores"][key]
        assert c.get(API + "?dimension=experience").json()["scored"] == 0
    assert not list(settings.cache_dir.rglob("*.parquet"))


def test_confirmed_collection_has_same_counts_across_channels(tmp_path, monkeypatch):
    from test_market_sentiment import _make_v2_snapshot

    settings = _settings(tmp_path)
    heat = HeatStore(settings.cache_dir)
    heat.save(_make_v2_snapshot(DAY))
    monkeypatch.setattr(op, "sleep", lambda _: None)
    monkeypatch.setattr(op, "now", lambda: STAMP)
    monkeypatch.setattr(HeatStore, "refresh", lambda *_: DAY)
    codes = ["600001", "600002", "600003"]
    monkeypatch.setattr(HeatStore, "forum_sample", lambda *a, **kw: (codes, "人气榜及热门概念"))
    calls = []

    def fetch(url, timeout):
        code = url.split(",")[1][:6]
        calls.append(code)
        data = json.loads(forum(code).split("=", 1)[1].strip().rstrip(";"))
        data["re"] = [
            dict(data["re"][1], post_id=i, post_title=t)
            for i, t in enumerate(
                [
                    "小白求教",
                    "今天复盘",
                    "生活费",
                    "满仓",
                    "割肉",
                    "满仓吗？",
                    "看涨",
                    "看平",
                    "震荡",
                    "利好",
                ]
            )
        ]
        return SimpleNamespace(text="var article_list=" + json.dumps(data))

    monkeypatch.setattr(op, "fetch", fetch)
    with TestClient(create_app(settings)) as c:
        assert c.get(BEHAVIOR).json()["rows"][0]["topics"]["reason"]
        for route, mode in [("opinion/refresh", "live"), ("refresh", "close")]:
            url = "/api/v1/market-heat/" + route
            assert c.post(url, json={"confirm": False, "forum": True}).status_code in (400, 422)
            assert c.post(url, json={"confirm": True, "forum": True}).status_code == 202
            row = c.get(BEHAVIOR + "?mode=" + mode).json()["rows"][0]["topics"]
            assert row["scores"] == dict.fromkeys(topics.TOPICS, 10)
            assert row["titles"] == 30 and row["bars"] == 3
            assert not row["reason"] and "groups" not in row
    assert calls == codes * 2
    for f in settings.cache_dir.glob("market-opinion*/**/*.parquet"):
        assert b"private" not in f.read_bytes()
