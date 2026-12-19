from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from test_platform_operations import _settings as authenticated
from test_web_workbench import _settings

from ai_quant_assistant.api.app import create_app
from ai_quant_assistant.providers import investor_sources as feeds
from ai_quant_assistant.providers.market_heat import FeedError
from ai_quant_assistant.research.investor_behavior import behavior_series
from ai_quant_assistant.storage.investor_behavior import market_behavior
from ai_quant_assistant.storage.live_opinion import LiveOpinionStore
from ai_quant_assistant.storage.market_heat import HeatStore, _atomic_write

BASE = "/api/v1/market-heat/behavior"


def _day(i):
    return (date(2025, 1, 1) + timedelta(days=i)).isoformat()


def _sources(i):
    meta = dict(status="ready", observed=_day(i) + "T15:30:00+08:00")
    return dict(
        vote=dict(**meta, up=75, down=25, total=100),
        forum=dict(**meta, bullish=5, bearish=5, neutral=90, posts=100, target=2, count=2),
        snowball=dict(**meta, count=200, discussions=100 + i),
    )


def test_history_threshold_midrank_and_contributions():
    records = {_day(i): _sources(i) for i in range(21)}
    rows = behavior_series(records)
    assert rows[-2]["activity"]["score"] is None
    assert "还需 1 次" in rows[-2]["activity"]["parts"][0]["reason"]
    latest = rows[-1]
    assert latest["activity"]["score"] == 80
    assert [p["points"] for p in latest["activity"]["parts"]] == [60, 20]
    assert latest["split"]["score"] == 75
    assert [p["raw"] for p in latest["split"]["parts"]] == [50, 100]
    records[_day(21)] = _sources(21)
    records[_day(21)]["vote"].update(total=5000, up=4975)
    assert behavior_series(records)[:-1] == rows
    records[_day(21)]["snowball"]["count"] = 199
    score = behavior_series(records)[-1]["activity"]
    assert score["score"] is None and score["weight"] == 40
    assert score["parts"][1]["points"] is None
    records[_day(21)] = dict(snowball=_sources(21)["snowball"])
    score = behavior_series(records)[-1]["activity"]
    assert score["score"] == 100 and score["weight"] == 60
    assert score["parts"][0]["points"] == 100


def test_bounded_window_includes_missing_snapshots():
    records = {_day(i): _sources(i) for i in range(151)}
    for i in range(90, 131):
        records[_day(i)] = {}
    rows = behavior_series(records)
    assert len(rows) == 90 and rows[0]["date"] == _day(61)
    assert rows[-1]["activity"]["score"] is None
    assert "历史 19 次" in rows[-1]["activity"]["parts"][0]["evidence"]


@pytest.mark.parametrize(
    "bad",
    [
        dict(count=1),
        dict(status="partial"),
        dict(posts=99),
        dict(bullish=4, neutral=91),
        dict(observed="2025-01-01T23:00:00+00:00"),
        dict(neutral=False),
        dict(day="2024-12-31"),
        dict(observed="2025-01-01"),
    ],
)
def test_exclude_bad_forum_and_keep_zero_score(bad):
    record = _sources(0)
    record["forum"].update(bad)
    record["vote"].update(up=30, down=0, total=30, last_error="private error")
    row = behavior_series({_day(0): record})[0]
    assert row["warnings"] and "private" not in str(row)
    assert row["split"]["score"] == 0 and row["split"]["weight"] == 50
    assert row["split"]["parts"][1]["reason"]
    record["vote"].update(up=29, total=29)
    assert behavior_series({_day(0): record})[0]["split"]["score"] is None


def test_independent_local_archives_and_corrupt_record(tmp_path):
    heat = HeatStore(tmp_path)
    live = LiveOpinionStore(heat)
    day = _day(0)
    record = _sources(0)
    heat.root.mkdir()
    heat.path(day).touch()
    path = tmp_path / "market-opinion-v1" / "vote" / heat.path(day).name
    _atomic_write(path.parent, path, [dict(day=day)], b"opinion", record["vote"])
    meta = dict(
        date=day,
        sources=[dict(key="tweet7d", count=200, observed=record["vote"]["observed"])],
        raw=dict(tweet7d=137),
    )
    _atomic_write(
        heat.attention.root, heat.attention.path(day), [dict(day=day)], b"attention", meta
    )
    assert market_behavior(heat, live, "auto", day)["mode"] == "close"
    for i in (0, 2):
        _atomic_write(
            live.root,
            live.path(_day(i)),
            [dict(day=_day(i))],
            b"live",
            dict(day=_day(i), sources=dict(forum=_sources(i)["forum"])),
        )
    result = market_behavior(heat, live, "auto", day)
    assert result["mode"] == "live" and len(result["rows"]) == 1
    assert result["rows"][0]["split"]["score"] == 100
    close = market_behavior(heat, live, "close", day)["rows"][0]
    assert close["split"]["score"] == 50
    assert "137 次" in close["activity"]["parts"][0]["evidence"]
    live.path(_day(1)).write_bytes(b"corrupt")
    assert market_behavior(heat, live, "live", _day(1))["rows"][-1]["split"]["score"] is None


def test_fan_history_orders_and_uses_last_sample_while_retaining_means(monkeypatch):
    def row(stamp, rate):
        return dict(
            srcSecurityCode="SZ002594",
            calcTime=stamp,
            newUidRate=f"{rate}%",
            oldUidRate=f"{100 - rate}%",
            unused="private",
        )

    rows = [
        row("2025-01-02 23:00:00", 30),
        row("2025-01-01 23:00:00", 10),
        row("2025-01-02 22:00:00", 20),
    ]
    monkeypatch.setattr(feeds, "_request", lambda *a, **kw: dict(data=rows))

    def read():
        return feeds.collect("fans", "002594", date(2025, 1, 2))

    assert read() == dict(
        count=3,
        new_mean=20,
        loyal_mean=80,
        history=[
            dict(date=_day(0), time="23:00:00", new=10, loyal=90),
            dict(date=_day(1), time="23:00:00", new=30, loyal=70),
        ],
    )
    for bad in [
        rows[0],
        row("2025-01-03 00:00:00", 10),
        row("bad", 10),
        dict(newUidRate="10%", oldUidRate="90%"),
        dict(rows[0], srcSecurityCode="SH600000"),
    ]:
        rows.append(bad)
        with pytest.raises(FeedError):
            read()
        rows.pop()


def test_behavior_routes_local_preview_and_auth(tmp_path, monkeypatch):
    monkeypatch.setattr(feeds, "_request", lambda *a, **kw: pytest.fail("unexpected network"))
    settings = _settings(tmp_path)
    with TestClient(create_app(settings)) as client:
        assert "投资者行为" in client.get("/market/heat/behavior").text
        assert client.get("/market/heat/behavior?code=bad").status_code == 422
        assert "更新关注" not in client.get("/market/heat/behavior?demo=true").text
        assert client.get(BASE + "?mode=bad").status_code == 422
        assert client.get(BASE + "?demo=true").json()["rows"][-1]["activity"]["score"] is not None
        assert client.get(BASE).json() == dict(demo=False, mode="live", rows=[])
    assert not list(settings.cache_dir.rglob("*.parquet"))
    protected = authenticated(
        tmp_path, web_password="test-password", web_session_secret="test-secret"
    )
    with TestClient(create_app(protected)) as client:
        assert client.get(BASE).status_code == 401
